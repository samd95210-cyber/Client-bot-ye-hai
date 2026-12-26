#!/usr/bin/env python3
"""Aniverse Arena — Production Single-File Async Telegram Bot (SQLite 3 Edition).

Built with Python 3.11+, ``python-telegram-bot`` v21+, and stdlib ``sqlite3``
using WAL journaling, foreign keys, and ACID ``BEGIN IMMEDIATE`` transactions.

Core highlights:
  • Original Prism/Obelisk visual identity in crisp English
  • Universal "‹ Back" & "✕ Cancel" navigation across sub-menus and flows
  • 7 store categories: Titles, Frames, Auras, Artifacts, Passes, Boosters & Crates
  • Stackable card collection (/cards, /mycards, /cardinfo <ID>) with rarity filters
  • Interactive 4-step Auction Upload Wizard with photo preview & channel posting
  • Live escrow bidding with automatic outbid refunds, auto-close & winner awards
  • AUCTION_CHAT_ID broadcasting & per-user opt-in notifications (/notify)
  • Owner-only /admin panel with granular permissions (auction, gift, notify, stats)
  • Daily quests & milestones (/quests), games, PvP duels, guilds & owner toolkit
  • CHECK (balance >= 0), immutable ledger (/history), rate limits & hot backups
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
# 1. CONFIGURATION, SETTINGS & LOGGING
# ============================================================================

load_dotenv()

IST = ZoneInfo("Asia/Kolkata")
ANON_GROUP_ID = "1087968824"

# Original Prism / Obelisk dividers (mobile-friendly width)
TOP_BAR = "◈ ──────────────────── ◈"
MID_BAR = "┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄"
BOX_END = "╰──────────────────────╯"

ADMIN_PERMS: tuple[str, ...] = ("auction", "gift", "notify", "stats")
RARITY_ORDER: tuple[str, ...] = ("Common", "Rare", "Epic", "Legendary", "Mythic")
AUCTION_RARITIES: tuple[str, ...] = ("Rare", "Epic", "Legendary", "Mythic")
RARITY_BADGE: dict[str, str] = {
    "Common": "⚪ Common",
    "Rare": "🔵 Rare",
    "Epic": "🟣 Epic",
    "Legendary": "🟠 Legendary",
    "Mythic": "🔴 Mythic",
}
RARITY_SHORT: dict[str, str] = {
    "Common": "⚪",
    "Rare": "🔵",
    "Epic": "🟣",
    "Legendary": "🟠",
    "Mythic": "🔴",
}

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
# 2. GAME CONFIG, EXPANDED STORE, CARDS, QUIZZES & QUESTS
# ============================================================================

CONFIG: dict[str, Any] = {
    "CHECKIN_REWARD": 1_000,
    "CHECKIN_STREAK_STEP": 100,
    "CHECKIN_STREAK_CAP": 1_000,
    "DICE_DAILY_LIMIT": 20,
    "DICE_MIN_BET": 1_000,
    "JACKPOT_DAILY_LIMIT": 10,
    "JACKPOT_WIN_3": 50_000,
    "JACKPOT_WIN_2": 20_000,
    "QUIZ_DAILY_LIMIT": 10,
    "QUIZ_MIN_BET": 1_000,
    "QUIZ_MULTIPLIERS": {"easy": 2, "medium": 3, "hard": 4},
    "BID_MIN_BET": 1_000,
    "BID_MAX_BET": 100_000,
    "BID_MODES": {
        "easy": {"label": "SAFE", "icon": "🟢", "bombs": 1, "step_mult": 0.3},
        "medium": {"label": "RISK", "icon": "🟡", "bombs": 2, "step_mult": 0.6},
        "hard": {"label": "BLAZE", "icon": "🔴", "bombs": 3, "step_mult": 1.0},
    },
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
    "AUTO_DELETE_SEC": 45,
    "MSG_COOLDOWN_SEC": 5.0,
    "XP": {"MSG": 10, "CHECKIN": 50, "GAME_PLAY": 20, "GAME_WIN": 40, "QUEST_BONUS": 100},
}

DEFAULT_CARDS: tuple[dict[str, str], ...] = (
    {"card_id": "C01", "name": "Rookie Blade", "anime": "Arena Origins", "rarity": "Common", "desc": "Balanced starter blade forged for first duels."},
    {"card_id": "C02", "name": "Lantern Scout", "anime": "Night Ward", "rarity": "Common", "desc": "Marks hidden paths across moonlit rooftops."},
    {"card_id": "C03", "name": "Drift Striker", "anime": "Pulse Circuit", "rarity": "Common", "desc": "Fast reflexes with zero hesitation."},
    {"card_id": "C04", "name": "Iron Vanguard", "anime": "Bastion Arc", "rarity": "Common", "desc": "Unbreakable shieldBearer of the outer gate."},
    {"card_id": "R01", "name": "Tidal Ronin", "anime": "Mist Chronicles", "rarity": "Rare", "desc": "Cuts through stormwaves with calm precision."},
    {"card_id": "R02", "name": "Ember Alchemist", "anime": "Ash & Seal", "rarity": "Rare", "desc": "Turns battle dust into blazing sigils."},
    {"card_id": "R03", "name": "Gale Archer", "anime": "Skyline Order", "rarity": "Rare", "desc": "Arrows that ride high-altitude currents."},
    {"card_id": "R04", "name": "Cipher Fox", "anime": "Neon District", "rarity": "Rare", "desc": "Phantom trickster of the digital market."},
    {"card_id": "E01", "name": "Crimson Ronin", "anime": "Blade Saga", "rarity": "Epic", "desc": "Scarlet steel tempered under an eclipse."},
    {"card_id": "E02", "name": "Void Conductor", "anime": "Astral Line", "rarity": "Epic", "desc": "Bends gravity along twin steel rails."},
    {"card_id": "E03", "name": "Frost Valkyrie", "anime": "North Spire", "rarity": "Epic", "desc": "Spear of glacial silence and sharp honor."},
    {"card_id": "L01", "name": "Solar Sovereign", "anime": "Crown of Dawn", "rarity": "Legendary", "desc": "Commands blazing noonfire across the arena."},
    {"card_id": "L02", "name": "Storm Leviathan", "anime": "Deep Horizon", "rarity": "Legendary", "desc": "Ancient thunder awakened beneath the tide."},
    {"card_id": "M01", "name": "Eclipse Monarch", "anime": "Zero Dynasty", "rarity": "Mythic", "desc": "Rules the veil between shadow and starlight."},
    {"card_id": "M02", "name": "Astral Architect", "anime": "Infinite Loom", "rarity": "Mythic", "desc": "Weaves timelines into gleaming prism shards."},
)

JACKPOT_REELS: tuple[str, ...] = ("💎", "🔥", "⚔️", "👑", "⚡", "🌀", "🐉", "🌟")
QUIZ_MODE_ICON: dict[str, str] = {"easy": "🟢", "medium": "🟡", "hard": "🔴"}

QUIZ_BANK: dict[str, tuple[dict[str, Any], ...]] = {
    "easy": (
        {"q": "Which ramen shop is Naruto's all-time favorite in Konoha?", "o": ("Ichiraku Ramen", "Ninja Noodle", "Leaf Bowl", "Sage Broth"), "a": 0},
        {"q": "What is the name of the Straw Hat Pirates' second ship?", "o": ("Going Merry", "Thousand Sunny", "Oro Jackson", "Polar Tang"), "a": 1},
        {"q": "In Dragon Ball, how many Dragon Balls are needed to summon Shenron?", "o": ("5", "6", "7", "9"), "a": 2},
        {"q": "Which breathing style does Tanjiro first train in?", "o": ("Flame", "Water", "Thunder", "Wind"), "a": 1},
        {"q": "Who writes the fake rules inside the Death Note notebook?", "o": ("L", "Light", "Ryuk", "Misa"), "a": 1},
        {"q": "What is the elite scouting branch in Attack on Titan?", "o": ("Garrison", "Survey Corps", "Military Police", "Watchers"), "a": 1},
        {"q": "What quirk power did All Might pass down to Izuku Midoriya?", "o": ("All For One", "Half-Cold", "One For All", "Explosion"), "a": 2},
        {"q": "Which sword-wielding friend joins Luffy as his first crew member?", "o": ("Sanji", "Zoro", "Usopp", "Brook"), "a": 1},
        {"q": "What city is home to Saitama in One-Punch Man?", "o": ("Z-City", "X-City", "K-City", "A-City"), "a": 0},
        {"q": "In Hunter x Hunter, what animal-like exam tests Nen aptitude using a leaf?", "o": ("Fire", "Water Divination", "Wind Bell", "Stone Test"), "a": 1},
    ),
    "medium": (
        {"q": "What is Ryomen Sukuna's Domain Expansion called?", "o": ("Unlimited Void", "Malevolent Shrine", "Horizon of Captivation", "Shadow Garden"), "a": 1},
        {"q": "In Bleach, what is the name of Ichigo's Bankai?", "o": ("Senbonzakura", "Tensa Zangetsu", "Ryujin Jakka", "Hyorinmaru"), "a": 1},
        {"q": "Which guild rank in Fairy Tail can accept S-Class quests?", "o": ("Bronze", "B-Class", "S-Class", "Iron"), "a": 2},
        {"q": "What material is used to forge Nichirin blades in Demon Slayer?", "o": ("Scarlet Crimson Iron Sand", "Lunar Silver", "Obsidian Alloy", "Star Ore"), "a": 0},
        {"q": "Who serves as Edward Elric's younger brother in Fullmetal Alchemist?", "o": ("Roy Mustang", "Alphonse Elric", "Winry Rockbell", "Scar"), "a": 1},
        {"q": "Which captain leads Squad 11 of the Gotei 13?", "o": ("Byakuya Kuchiki", "Kenpachi Zaraki", "Toshiro Hitsugaya", "Shunsui Kyoraku"), "a": 1},
        {"q": "In Solo Leveling, what is the title of Jinwoo's ultimate class?", "o": ("Blood Knight", "Shadow Monarch", "Void Mage", "Storm Lord"), "a": 1},
        {"q": "Which Devil Fruit does Trafalgar Law possess?", "o": ("Gura Gura", "Ope Ope", "Mera Mera", "Hana Hana"), "a": 1},
        {"q": "In Haikyu!!, what nickname does Hinata and Kageyama's quick attack earn?", "o": ("Minus Tempo", "Sky Drop", "Ghost Spike", "Zero Step"), "a": 0},
        {"q": "What is the name of Killua's family estate mountain?", "o": ("Kukuroo Mountain", "Whale Peak", "Zaban Cliff", "Yorknew Ridge"), "a": 0},
    ),
    "hard": (
        {"q": "What is the exact name of Trafalgar Law's yellow submarine?", "o": ("Oro Jackson", "Polar Tang", "Red Force", "Moby Dick"), "a": 1},
        {"q": "In JoJo's Bizarre Adventure Part 5, what stand arrow upgrade awakens?", "o": ("Act 4", "Over Heaven", "Requiem", "Prime"), "a": 2},
        {"q": "Who originally forged the Enma katana carried by Zoro?", "o": ("Shimotsuki Kozaburo", "Tenguyama Hitetsu", "Kurozumi Orochi", "Kawamatsu"), "a": 0},
        {"q": "In Steins;Gate, what is the Divergence value of the Steins Gate worldline?", "o": ("0.571024%", "1.048596%", "1.130426%", "0.337187%"), "a": 1},
        {"q": "What is the name of the secret organization led by Chrollo Lucilfer?", "o": ("Akatsuki", "Phantom Troupe", "Espada", "Homunculi"), "a": 1},
        {"q": "In Code Geass, what is Lelouch's tactical alias behind the mask?", "o": ("Null", "Zero", "Vector", "Rook"), "a": 1},
        {"q": "Which alchemy law forbids creating something from nothing?", "o": ("Equivalent Exchange", "Inverse Alchemy", "Soul Resonance", "Gate Binding"), "a": 0},
        {"q": "In Mob Psycho 100, what percentage triggers Shigeo's ???% state?", "o": ("100% calm", "Beyond 100% unconscious", "50% rage", "0% drain"), "a": 1},
        {"q": "Who created the Evangelion Magi supercomputer system?", "o": ("Gendo Ikari", "Naoko Akagi", "Ryoji Kaji", "Kozo Fuyutsuki"), "a": 1},
        {"q": "In Vinland Saga, what is Thorfinn's father Thors famously known as?", "o": ("Troll of Jom", "Blade of Iceland", "Iron Wolf", "Red Oar"), "a": 0},
    ),
}

GUILD_TITLES: tuple[dict[str, Any], ...] = (
    {"id": "GT1", "name": "Vanguard", "emoji": "🛡️", "price": 0},
    {"id": "GT2", "name": "Syndicate", "emoji": "⚡", "price": 250_000},
    {"id": "GT3", "name": "Sovereigns", "emoji": "👑", "price": 1_000_000},
    {"id": "GT4", "name": "Celestial", "emoji": "🌟", "price": 5_000_000},
)

STORE_CATEGORIES: dict[str, dict[str, str]] = {
    "titles": {"icon": "👑", "title": "Titles", "subtitle": "Prestige badges shown on your profile card (auto-equipped)."},
    "frames": {"icon": "🖼️", "title": "Avatar Frames", "subtitle": "Decorative borders rendered around your rank header."},
    "auras": {"icon": "🌀", "title": "Auras", "subtitle": "Ambient energy tags displayed under your arena title."},
    "artifacts": {"icon": "⚡", "title": "Artifacts", "subtitle": "Rare collector relics preserved in your vault."},
    "passes": {"icon": "🎟️", "title": "Passes", "subtitle": "Prestige arena memberships and collector credentials."},
    "boosters": {"icon": "🧪", "title": "Boosters", "subtitle": "Active perks — double XP, win bonuses, and streak shields."},
    "crates": {"icon": "🎁", "title": "Mystery Crates", "subtitle": "Buy and open crates right here for coins, perks & cards."},
}

STORE_ITEMS: dict[str, tuple[dict[str, Any], ...]] = {
    "titles": (
        {"id": "T01", "name": "Pirate King", "emoji": "🏴‍☠️", "tier": "Elite", "price": 1_000_000, "desc": "Ruler of uncharted seas and fearless duelists."},
        {"id": "T02", "name": "Dragon Lord", "emoji": "🐉", "tier": "Elite", "price": 1_500_000, "desc": "Commands ancient skies and endless flame."},
        {"id": "T03", "name": "Blade Hashira", "emoji": "⚔️", "tier": "Rare", "price": 2_500_000, "desc": "Master of swift strikes and flawless discipline."},
        {"id": "T04", "name": "Soul Reaper", "emoji": "🗡️", "tier": "Rare", "price": 4_000_000, "desc": "Balances spirit and steel with zero tremor."},
        {"id": "T05", "name": "Ascended Saiyan", "emoji": "🔥", "tier": "Epic", "price": 6_500_000, "desc": "Breaks every ceiling when the stakes spike."},
        {"id": "T06", "name": "Storm Sovereign", "emoji": "🌩️", "tier": "Epic", "price": 10_000_000, "desc": "Turns every clash into an electric spectacle."},
        {"id": "T07", "name": "Grand Hokage", "emoji": "🧥", "tier": "Legend", "price": 16_000_000, "desc": "Trusted emblem of leadership across the arena."},
        {"id": "T08", "name": "Astral Deity", "emoji": "✨", "tier": "Legend", "price": 25_000_000, "desc": "Shines above mortal ladders and vault records."},
        {"id": "T09", "name": "Shadow Monarch", "emoji": "🌑", "tier": "Mythic", "price": 35_000_000, "desc": "Arises undefeated from every high-stakes duel."},
        {"id": "T10", "name": "King of Curses", "emoji": "👑", "tier": "Mythic", "price": 50_000_000, "desc": "The apex emblem of Aniverse Arena."},
    ),
    "frames": (
        {"id": "F01", "name": "Prism Edge", "emoji": "◇", "tier": "Rare", "price": 25_000, "wrap": ("◇", "◇"), "desc": "Clean crystalline brackets for your rank card."},
        {"id": "F02", "name": "Obsidian Gate", "emoji": "▣", "tier": "Epic", "price": 75_000, "wrap": ("⟦", "⟧"), "desc": "Heavy double-walled frame of forged obsidian."},
        {"id": "F03", "name": "Starlight Halo", "emoji": "✦", "tier": "Legend", "price": 200_000, "wrap": ("✦〔", "〕✦"), "desc": "Radiant twin-star crest around your name."},
        {"id": "F04", "name": "Dragon Crest", "emoji": "🐉", "tier": "Mythic", "price": 500_000, "wrap": ("🐉《", "》🐉"), "desc": "Mythic scaled border for feared challengers."},
        {"id": "F05", "name": "Crown Sanctum", "emoji": "👑", "tier": "Mythic", "price": 1_200_000, "wrap": ("👑〖", "〗👑"), "desc": "Royal sovereign border for top collectors."},
    ),
    "auras": (
        {"id": "R01", "name": "Crimson Mist", "emoji": "🔴", "tier": "Rare", "price": 40_000, "desc": "Swirling scarlet haze around your profile stats."},
        {"id": "R02", "name": "Azure Surge", "emoji": "🔵", "tier": "Rare", "price": 60_000, "desc": "Crisp electric-blue arc humming with focus."},
        {"id": "R03", "name": "Violet Eclipse", "emoji": "🟣", "tier": "Epic", "price": 150_000, "desc": "Deep nebula halo worn by seasoned collectors."},
        {"id": "R04", "name": "Solar Flare", "emoji": "🟠", "tier": "Legend", "price": 400_000, "desc": "Golden coronal blaze radiating peak prestige."},
        {"id": "R05", "name": "Zero Void", "emoji": "⚫", "tier": "Mythic", "price": 1_000_000, "desc": "Silent event-horizon pulse of pure mastery."},
    ),
    "artifacts": (
        {"id": "A01", "name": "Chrono Compass", "emoji": "🧭", "tier": "Rare", "price": 50_000, "desc": "Points straight toward high-value auctions."},
        {"id": "A02", "name": "Phoenix Feather", "emoji": "🪶", "tier": "Epic", "price": 180_000, "desc": "Warm ember relic treasured by duelists."},
        {"id": "A03", "name": "Aegis Sigil", "emoji": "🛡️", "tier": "Epic", "price": 300_000, "desc": "Engraved crest of an ancient arena champion."},
        {"id": "A04", "name": "Infinity Dice", "emoji": "🎲", "tier": "Legend", "price": 850_000, "desc": "Collector die carved from polished meteor glass."},
        {"id": "A05", "name": "Prism Core", "emoji": "💎", "tier": "Mythic", "price": 2_500_000, "desc": "Flawless heart crystal powering the vault."},
    ),
    "passes": (
        {"id": "P01", "name": "Collector Pass", "emoji": "🎫", "tier": "Rare", "price": 100_000, "desc": "Marks you as a verified card vault collector."},
        {"id": "P02", "name": "Duelist Seal", "emoji": "⚔️", "tier": "Epic", "price": 250_000, "desc": "Official arena license for veteran challengers."},
        {"id": "P03", "name": "Auction VIP", "emoji": "🛎️", "tier": "Legend", "price": 750_000, "desc": "Front-row bidder badge in live auction halls."},
        {"id": "P04", "name": "Founder Key", "emoji": "🗝️", "tier": "Mythic", "price": 3_000_000, "desc": "Timeless golden pass reserved for legends."},
    ),
    "boosters": (
        {"id": "B01", "name": "2x XP Elixir (24h)", "emoji": "⚗️", "tier": "Perk", "price": 12_000, "desc": "Doubles all XP gains from games, quests & chat for 24 hours."},
        {"id": "B02", "name": "Fortune Charm (3×)", "emoji": "🍀", "tier": "Perk", "price": 18_000, "desc": "Adds +10% bonus coins on your next 3 Dice, Quiz, or Mines wins."},
        {"id": "B03", "name": "Streak Shield", "emoji": "🛡️", "tier": "Perk", "price": 10_000, "desc": "Automatically saves your /checkin streak if you miss a day."},
        {"id": "B04", "name": "XP Tome (+500 XP)", "emoji": "📘", "tier": "Perk", "price": 20_000, "desc": "Instantly grants +500 XP straight to your arena level."},
    ),
    "crates": (
        {"id": "K01", "name": "Bronze Crate", "emoji": "📦", "tier": "Crate", "price": 2_500, "desc": "Contains coins ($1k–$8k) or a Common/Rare card."},
        {"id": "K02", "name": "Prism Crate", "emoji": "🧰", "tier": "Crate", "price": 15_000, "desc": "Contains coins ($8k–$45k), a perk, or a Rare/Epic card."},
        {"id": "K03", "name": "Mythic Crate", "emoji": "🎁", "tier": "Crate", "price": 75_000, "desc": "High odds of Epic/Legendary/Mythic cards or $35k–$180k."},
    ),
}

QUEST_DEFS: tuple[dict[str, Any], ...] = (
    {"key": "q_checkin", "title": "Daily Spark", "desc": "Claim your /checkin bonus", "target": 1, "coins": 1_000, "xp": 50},
    {"key": "q_games", "title": "Arena Contender", "desc": "Play 3 games (Dice, Jackpot, Quiz, Mines)", "target": 3, "coins": 3_000, "xp": 120},
    {"key": "q_wins", "title": "Victory Streak", "desc": "Win 2 arena matches", "target": 2, "coins": 4_500, "xp": 150},
    {"key": "q_msgs", "title": "Tavern Regular", "desc": "Send 10 group messages", "target": 10, "coins": 2_000, "xp": 100},
)

LEDGER_ICONS: dict[str, str] = {
    "checkin": "🌅", "dice": "🎲", "jackpot": "🎰", "quiz": "🧠", "bid": "💣",
    "attack": "⚔️", "transfer_in": "📥", "transfer_out": "📤", "store": "🛒",
    "crate": "🎁", "guild": "🛡️", "gift": "🎀", "auction": "🔨", "quest": "📜",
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
    if re.fullmatch(r"[A-Z0-9][A-Z0-9_-]{0,11}", cid):
        return cid
    return None


def is_anonymous_group_actor(user: TgUser | None) -> bool:
    return user is None or user.is_bot or str(user.id) == ANON_GROUP_ID


def find_store_item(cat_key: str, item_id: str) -> dict[str, Any] | None:
    return next((it for it in STORE_ITEMS.get(cat_key, ()) if it["id"] == item_id), None)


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
    return round(1.0 + len(game["opened"]) * float(game["step_mult"]), 2)


def calc_bid_payout(game: dict[str, Any]) -> int:
    return int(round(game["bet"] * calc_bid_multiplier(game)))


def calc_next_min_bid(current_bid: int, starting_bid: int, bid_count: int) -> int:
    if bid_count == 0:
        return starting_bid
    inc = max(CONFIG["AUCTION_MIN_INCREMENT_ABS"], int(current_bid * CONFIG["AUCTION_MIN_INCREMENT_PCT"]))
    return current_bid + inc


def format_card_rarity(rarity: str) -> str:
    return RARITY_BADGE.get(rarity, rarity)


# ============================================================================
# 4. ASYNC SQLITE 3 ACID REPOSITORY LAYER (WAL + FK + CHECK CONSTRAINTS)
# ============================================================================

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    telegram_id         TEXT PRIMARY KEY,
    name                TEXT NOT NULL DEFAULT 'Player',
    username            TEXT,
    balance             INTEGER NOT NULL DEFAULT 0 CHECK (balance >= 0),
    xp                  INTEGER NOT NULL DEFAULT 0 CHECK (xp >= 0),
    wins                INTEGER NOT NULL DEFAULT 0,
    losses              INTEGER NOT NULL DEFAULT 0,
    bid_wins            INTEGER NOT NULL DEFAULT 0,
    bid_losses          INTEGER NOT NULL DEFAULT 0,
    attack_wins         INTEGER NOT NULL DEFAULT 0,
    attack_losses       INTEGER NOT NULL DEFAULT 0,
    equipped_title      TEXT,
    equipped_frame      TEXT,
    equipped_aura       TEXT,
    notify_opt_in       INTEGER NOT NULL DEFAULT 1,
    xp_boost_until      REAL NOT NULL DEFAULT 0,
    luck_boost_charges  INTEGER NOT NULL DEFAULT 0 CHECK (luck_boost_charges >= 0),
    streak_shields      INTEGER NOT NULL DEFAULT 0 CHECK (streak_shields >= 0),
    checkin_streak      INTEGER NOT NULL DEFAULT 0,
    last_checkin_date   TEXT,
    daily_date          TEXT NOT NULL DEFAULT '',
    daily_checked_in    INTEGER NOT NULL DEFAULT 0,
    daily_dice_used     INTEGER NOT NULL DEFAULT 0,
    daily_jackpot_used  INTEGER NOT NULL DEFAULT 0,
    daily_quiz_used     INTEGER NOT NULL DEFAULT 0,
    daily_attack_used   INTEGER NOT NULL DEFAULT 0,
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

CREATE TABLE IF NOT EXISTS user_quests (
    telegram_id     TEXT NOT NULL,
    quest_date      TEXT NOT NULL,
    quest_key       TEXT NOT NULL,
    progress        INTEGER NOT NULL DEFAULT 0,
    target          INTEGER NOT NULL,
    claimed         INTEGER NOT NULL DEFAULT 0,
    reward_coins    INTEGER NOT NULL,
    reward_xp       INTEGER NOT NULL,
    PRIMARY KEY (telegram_id, quest_date, quest_key),
    FOREIGN KEY (telegram_id) REFERENCES users(telegram_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS trades (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_id       TEXT NOT NULL,
    receiver_id     TEXT NOT NULL,
    offer_card_id   TEXT,
    status          TEXT NOT NULL DEFAULT 'coming_soon',
    created_at      TEXT NOT NULL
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
        conn.execute("INSERT OR IGNORE INTO global_state (key, int_value, text_value) VALUES ('vault', 0, '')")
        conn.execute(
            "INSERT OR IGNORE INTO global_state (key, int_value, text_value) VALUES ('auction_chat_id', 0, ?)",
            (self.default_auction_chat_id or "",),
        )
        conn.execute("INSERT OR IGNORE INTO global_state (key, int_value, text_value) VALUES ('notify_enabled', 1, '')")
        # Remove any stale anonymous group records
        conn.execute("DELETE FROM users WHERE telegram_id = ?", (ANON_GROUP_ID,))
        # Seed default card catalog (idempotent)
        ts = self._ts()
        for c in DEFAULT_CARDS:
            conn.execute(
                """
                INSERT OR IGNORE INTO card_catalog (card_id, name, anime, rarity, photo_file_id, description, created_by, created_at)
                VALUES (?, ?, ?, ?, NULL, ?, 'system', ?)
                """,
                (c["card_id"], c["name"], c["anime"], c["rarity"], c["desc"], ts),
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

    def _ensure_quests(self, conn: sqlite3.Connection, tid: str, today: str) -> None:
        for q in QUEST_DEFS:
            conn.execute(
                """
                INSERT OR IGNORE INTO user_quests (telegram_id, quest_date, quest_key, progress, target, claimed, reward_coins, reward_xp)
                VALUES (?, ?, ?, 0, ?, 0, ?, ?)
                """,
                (tid, today, q["key"], q["target"], q["coins"], q["xp"]),
            )

    def _bump_quest(self, conn: sqlite3.Connection, tid: str, quest_key: str, step: int = 1) -> None:
        today = get_today_ist()
        self._ensure_quests(conn, tid, today)
        conn.execute(
            """
            UPDATE user_quests
            SET progress = MIN(target, progress + ?)
            WHERE telegram_id = ? AND quest_date = ? AND quest_key = ?
            """,
            (step, tid, today, quest_key),
        )

    def _xp_gain_value(self, row: sqlite3.Row, base_xp: int) -> int:
        if float(row["xp_boost_until"] or 0.0) > time.time():
            return base_xp * 2
        return base_xp

    def _consume_luck_bonus(self, conn: sqlite3.Connection, row: sqlite3.Row, gross_profit: int) -> tuple[int, bool]:
        """Consume 1 Fortune Charm charge for +10% bonus on positive game profits."""
        if gross_profit <= 0 or int(row["luck_boost_charges"] or 0) <= 0:
            return 0, False
        bonus = int(round(gross_profit * 0.10))
        if bonus <= 0:
            return 0, False
        conn.execute(
            "UPDATE users SET luck_boost_charges = MAX(0, luck_boost_charges - 1) WHERE telegram_id = ?",
            (row["telegram_id"],),
        )
        return bonus, True

    def _hydrate_rollover(self, conn: sqlite3.Connection, tid: str, today: str, this_week: str) -> sqlite3.Row | None:
        row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
        if row is None:
            return None
        updates: list[str] = []
        params: list[Any] = []
        if row["daily_date"] != today:
            updates.extend([
                "daily_date = ?", "daily_checked_in = 0", "daily_dice_used = 0",
                "daily_jackpot_used = 0", "daily_quiz_used = 0", "daily_attack_used = 0", "daily_msgs = 0",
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
        gm = conn.execute("SELECT guild_id, role FROM guild_members WHERE telegram_id = ?", (tid,)).fetchone()
        d["guild_id"] = int(gm["guild_id"]) if gm else None
        d["guild_role"] = gm["role"] if gm else None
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

    # --- Settings / Global State ---

    def _sync_get_state_text(self, key: str) -> str:
        with self._lock:
            row = self._require_conn().execute("SELECT text_value FROM global_state WHERE key = ?", (key,)).fetchone()
            return str(row[0]) if row else ""

    async def get_auction_chat_id(self) -> str | None:
        val = await asyncio.to_thread(self._sync_get_state_text, "auction_chat_id")
        val = val.strip()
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

    # --- Users & Profiles ---

    def _sync_get_user(self, tid: str, name: str, username: str | None) -> dict[str, Any]:
        today, this_week, ts = get_today_ist(), get_week_key_ist(), self._ts()
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if row is None:
                conn.execute(
                    """
                    INSERT INTO users (telegram_id, name, username, daily_date, weekly_key, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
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

    # --- Leaderboard ---

    def _sync_leaderboard(self, page: int, caller_id: str | None) -> dict[str, Any]:
        with self._lock:
            conn = self._require_conn()
            vault = int(conn.execute("SELECT int_value FROM global_state WHERE key = 'vault'").fetchone()[0])
            total_users = int(conn.execute("SELECT COUNT(*) FROM users WHERE telegram_id != ?", (ANON_GROUP_ID,)).fetchone()[0])
            if page == 1:
                rows = [dict(r) for r in conn.execute("SELECT telegram_id, name, balance FROM users WHERE telegram_id != ? ORDER BY balance DESC LIMIT 10", (ANON_GROUP_ID,)).fetchall()]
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
            rows = [dict(r) for r in conn.execute("SELECT telegram_id, name, xp FROM users WHERE telegram_id != ? ORDER BY xp DESC LIMIT 10", (ANON_GROUP_ID,)).fetchall()]
            caller = conn.execute("SELECT xp FROM users WHERE telegram_id = ?", (caller_id,)).fetchone() if caller_id else None
            my_pos = (1 + int(conn.execute("SELECT COUNT(*) FROM users WHERE xp > ? AND telegram_id != ?", (caller[0], ANON_GROUP_ID)).fetchone()[0])) if caller else None
            return {"rows": rows, "total_users": total_users, "my_pos": my_pos, "my_val": int(caller[0]) if caller else 0, "vault": vault}

    async def get_leaderboard(self, page: int, caller_id: str | None) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_leaderboard, page, caller_id)

    # --- Check-in with Streak Shield & Bonus ---

    def _sync_claim_checkin(self, tid: str) -> tuple[bool, dict[str, Any], int, int, bool]:
        today, yesterday = get_today_ist(), get_yesterday_ist()
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, today, get_week_key_ist())
            if row is None:
                raise ValueError("User not found")
            if row["daily_checked_in"]:
                return False, self._attach_relations(conn, row), 0, 0, False
            shield_used = False
            if row["last_checkin_date"] == yesterday:
                streak = int(row["checkin_streak"]) + 1
            elif row["last_checkin_date"] and int(row["checkin_streak"]) > 0 and int(row["streak_shields"]) > 0:
                streak = int(row["checkin_streak"]) + 1
                shield_used = True
                conn.execute("UPDATE users SET streak_shields = MAX(0, streak_shields - 1) WHERE telegram_id = ?", (tid,))
            else:
                streak = 1
            streak_bonus = min(CONFIG["CHECKIN_STREAK_CAP"], max(0, (streak - 1) * CONFIG["CHECKIN_STREAK_STEP"]))
            total_reward = CONFIG["CHECKIN_REWARD"] + streak_bonus
            xp_gain = self._xp_gain_value(row, CONFIG["XP"]["CHECKIN"])
            conn.execute(
                """
                UPDATE users SET daily_checked_in = 1, checkin_streak = ?, last_checkin_date = ?,
                       balance = balance + ?, xp = xp + ?, updated_at = ?
                WHERE telegram_id = ?
                """,
                (streak, today, total_reward, xp_gain, self._ts(), tid),
            )
            self._bump_quest(conn, tid, "q_checkin", 1)
            note = f"Day {streak} streak (+${fmt(streak_bonus)})" + (" [Shield]" if shield_used else "")
            self._log_txn(conn, "checkin", tid, total_reward, note=note)
            updated = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            return True, self._attach_relations(conn, updated), total_reward, streak_bonus, shield_used

    async def claim_checkin(self, tg_user: TgUser) -> tuple[bool, dict[str, Any], int, int, bool]:
        await self.get_user(tg_user)
        return await asyncio.to_thread(self._sync_claim_checkin, str(tg_user.id))

    # --- Games: Dice, Jackpot, Quiz, Mines (/bid) ---

    def _sync_try_start_dice(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
            if row["daily_dice_used"] >= CONFIG["DICE_DAILY_LIMIT"]:
                return "limit", dict(row)
            if row["balance"] < amount:
                return "balance", dict(row)
            conn.execute("UPDATE users SET balance = balance - ?, daily_dice_used = daily_dice_used + 1, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), tid))
            return "ok", dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def try_start_dice(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_try_start_dice, tid, amount)

    def _sync_settle_dice(self, tid: str, bet: int, rolled: int) -> tuple[dict[str, Any], int]:
        payout = bet * rolled
        profit = payout - bet
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            luck_bonus, _ = self._consume_luck_bonus(conn, row, profit)
            xp_gain = self._xp_gain_value(row, CONFIG["XP"]["GAME_WIN"] if rolled > 1 else CONFIG["XP"]["GAME_PLAY"])
            conn.execute(
                "UPDATE users SET balance = balance + ?, wins = wins + ?, losses = losses + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                (payout + luck_bonus, 1 if rolled > 1 else 0, 0 if rolled > 1 else 1, xp_gain, self._ts(), tid),
            )
            self._bump_quest(conn, tid, "q_games", 1)
            if rolled > 1:
                self._bump_quest(conn, tid, "q_wins", 1)
            if profit + luck_bonus > 0:
                self._log_txn(conn, "dice", tid, profit + luck_bonus, note=f"Dice {rolled}x" + (f" (+${fmt(luck_bonus)} charm)" if luck_bonus else ""))
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()), luck_bonus

    async def settle_dice(self, tid: str, bet: int, rolled: int) -> tuple[dict[str, Any], int]:
        return await asyncio.to_thread(self._sync_settle_dice, tid, bet, rolled)

    async def refund_dice(self, tid: str, amount: int) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute("UPDATE users SET balance = balance + ?, daily_dice_used = MAX(0, daily_dice_used - 1) WHERE telegram_id = ?", (amount, tid))

        await asyncio.to_thread(_run)

    def _sync_try_start_jackpot(self, tid: str) -> tuple[bool, dict[str, Any]]:
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
            if row["daily_jackpot_used"] >= CONFIG["JACKPOT_DAILY_LIMIT"]:
                return False, dict(row)
            conn.execute("UPDATE users SET daily_jackpot_used = daily_jackpot_used + 1, updated_at = ? WHERE telegram_id = ?", (self._ts(), tid))
            return True, dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def try_start_jackpot(self, tid: str) -> tuple[bool, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_try_start_jackpot, tid)

    def _sync_settle_jackpot(self, tid: str, reward: int, match_label: str) -> dict[str, Any]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            xp_gain = self._xp_gain_value(row, CONFIG["XP"]["GAME_WIN"] if reward > 0 else CONFIG["XP"]["GAME_PLAY"])
            conn.execute(
                "UPDATE users SET balance = balance + ?, wins = wins + ?, losses = losses + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                (reward, 1 if reward > 0 else 0, 1 if reward == 0 else 0, xp_gain, self._ts(), tid),
            )
            self._bump_quest(conn, tid, "q_games", 1)
            if reward > 0:
                self._bump_quest(conn, tid, "q_wins", 1)
                self._log_txn(conn, "jackpot", tid, reward, note=match_label)
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def settle_jackpot(self, tid: str, reward: int, match_label: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_settle_jackpot, tid, reward, match_label)

    async def refund_jackpot(self, tid: str) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute("UPDATE users SET daily_jackpot_used = MAX(0, daily_jackpot_used - 1) WHERE telegram_id = ?", (tid,))

        await asyncio.to_thread(_run)

    def _sync_try_start_quiz(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        with self._tx() as conn:
            row = self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
            if row["daily_quiz_used"] >= CONFIG["QUIZ_DAILY_LIMIT"]:
                return "limit", dict(row)
            if row["balance"] < amount:
                return "balance", dict(row)
            conn.execute("UPDATE users SET balance = balance - ?, daily_quiz_used = daily_quiz_used + 1, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), tid))
            return "ok", dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def try_start_quiz(self, tid: str, amount: int) -> tuple[str, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_try_start_quiz, tid, amount)

    def _sync_settle_quiz(self, tid: str, bet: int, payout: int, is_right: bool, mode: str) -> tuple[dict[str, Any], int]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            xp_gain = self._xp_gain_value(row, CONFIG["XP"]["GAME_WIN"] if is_right else CONFIG["XP"]["GAME_PLAY"])
            luck_bonus = 0
            self._bump_quest(conn, tid, "q_games", 1)
            if is_right:
                luck_bonus, _ = self._consume_luck_bonus(conn, row, payout - bet)
                self._bump_quest(conn, tid, "q_wins", 1)
                conn.execute("UPDATE users SET balance = balance + ?, wins = wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?", (payout + luck_bonus, xp_gain, self._ts(), tid))
                self._log_txn(conn, "quiz", tid, (payout - bet) + luck_bonus, note=f"Won {mode} quiz")
            else:
                conn.execute("UPDATE users SET losses = losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?", (xp_gain, self._ts(), tid))
                self._add_vault(conn, bet)
                self._log_txn(conn, "quiz", tid, -bet, note=f"Lost {mode} quiz")
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()), luck_bonus

    async def settle_quiz(self, tid: str, bet: int, payout: int, is_right: bool, mode: str) -> tuple[dict[str, Any], int]:
        return await asyncio.to_thread(self._sync_settle_quiz, tid, bet, payout, is_right, mode)

    async def refund_quiz(self, tid: str, amount: int) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute("UPDATE users SET balance = balance + ?, daily_quiz_used = MAX(0, daily_quiz_used - 1) WHERE telegram_id = ?", (amount, tid))

        await asyncio.to_thread(_run)

    def _sync_try_start_bid(self, tid: str, amount: int) -> tuple[bool, dict[str, Any]]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if row["balance"] < amount:
                return False, dict(row)
            conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), tid))
            return True, dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone())

    async def try_start_bid(self, tid: str, amount: int) -> tuple[bool, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_try_start_bid, tid, amount)

    def _sync_settle_bid(self, tid: str, bet: int, payout: int, won: bool, mult: float, mode: str) -> tuple[dict[str, Any], int]:
        with self._tx() as conn:
            row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            xp_gain = self._xp_gain_value(row, CONFIG["XP"]["GAME_WIN"] if won else CONFIG["XP"]["GAME_PLAY"])
            luck_bonus = 0
            self._bump_quest(conn, tid, "q_games", 1)
            if won:
                luck_bonus, _ = self._consume_luck_bonus(conn, row, payout - bet)
                self._bump_quest(conn, tid, "q_wins", 1)
                conn.execute(
                    "UPDATE users SET balance = balance + ?, wins = wins + 1, bid_wins = bid_wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (payout + luck_bonus, xp_gain, self._ts(), tid),
                )
                self._log_txn(conn, "bid", tid, (payout - bet) + luck_bonus, note=f"Mines {mode} cashout {mult:.1f}x")
            else:
                conn.execute(
                    "UPDATE users SET losses = losses + 1, bid_losses = bid_losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (xp_gain, self._ts(), tid),
                )
                self._add_vault(conn, bet)
                self._log_txn(conn, "bid", tid, -bet, note=f"Mines {mode} bomb hit")
            return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()), luck_bonus

    async def settle_bid(self, tid: str, bet: int, payout: int, won: bool, mult: float, mode: str) -> tuple[dict[str, Any], int]:
        return await asyncio.to_thread(self._sync_settle_bid, tid, bet, payout, won, mult, mode)

    async def refund_bid(self, tid: str, amount: int) -> None:
        def _run() -> None:
            with self._tx() as conn:
                conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (amount, tid))

        await asyncio.to_thread(_run)

    # --- PvP Duels & Transfers ---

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
                    self._log_txn(conn, "attack", defender_id, -penalty, note="Duel declined penalty (5% to vault)")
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
                w_row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (w_id,)).fetchone()
                l_row = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (l_id,)).fetchone()
                conn.execute(
                    "UPDATE users SET balance = balance + ?, wins = wins + 1, attack_wins = attack_wins + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (refund + stolen, self._xp_gain_value(w_row, CONFIG["XP"]["GAME_WIN"]), ts, w_id),
                )
                conn.execute(
                    "UPDATE users SET losses = losses + 1, attack_losses = attack_losses + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (self._xp_gain_value(l_row, CONFIG["XP"]["GAME_PLAY"]), ts, l_id),
                )
                self._bump_quest(conn, w_id, "q_games", 1)
                self._bump_quest(conn, w_id, "q_wins", 1)
                self._bump_quest(conn, l_id, "q_games", 1)
                self._log_txn(conn, "attack", w_id, stolen, target_id=l_id, note="Duel win (25% spoils)")
                self._log_txn(conn, "attack", l_id, -stolen, target_id=w_id, note="Duel defeat (-25%)")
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

    # --- Expanded Store (Titles, Frames, Auras, Artifacts, Passes, Boosters, Crates) ---

    def _sync_buy_store_item(self, tid: str, cat_key: str, item: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        is_title = cat_key == "titles"
        is_frame = cat_key == "frames"
        is_aura = cat_key == "auras"
        is_consumable = cat_key in ("boosters", "crates")
        with self._tx() as conn:
            u = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
            if not u:
                return "missing", None
            if not is_consumable:
                if is_title:
                    if conn.execute("SELECT 1 FROM user_titles WHERE telegram_id = ? AND title_id = ?", (tid, item["id"])).fetchone():
                        return "owned", self._attach_relations(conn, u)
                else:
                    if conn.execute("SELECT 1 FROM user_inventory WHERE telegram_id = ? AND item_id = ? AND quantity > 0", (tid, item["id"])).fetchone():
                        return "owned", self._attach_relations(conn, u)
            if u["balance"] < item["price"]:
                return "balance", self._attach_relations(conn, u)

            ts = self._ts()
            conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (item["price"], ts, tid))
            if is_title:
                conn.execute("INSERT INTO user_titles (telegram_id, title_id, unlocked_at) VALUES (?, ?, ?)", (tid, item["id"], ts))
                conn.execute("UPDATE users SET equipped_title = ? WHERE telegram_id = ?", (item["id"], tid))
            elif cat_key == "boosters":
                if item["id"] == "B01":
                    base = max(time.time(), float(u["xp_boost_until"] or 0.0))
                    conn.execute("UPDATE users SET xp_boost_until = ? WHERE telegram_id = ?", (base + 86400.0, tid))
                elif item["id"] == "B02":
                    conn.execute("UPDATE users SET luck_boost_charges = luck_boost_charges + 3 WHERE telegram_id = ?", (tid,))
                elif item["id"] == "B03":
                    conn.execute("UPDATE users SET streak_shields = streak_shields + 1 WHERE telegram_id = ?", (tid,))
                elif item["id"] == "B04":
                    conn.execute("UPDATE users SET xp = xp + 500 WHERE telegram_id = ?", (tid,))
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
            result: dict[str, Any]
            if crate_id == "K01":
                if roll < 0.55:
                    coins = random.randint(1_000, 8_000)
                    conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (coins, tid))
                    self._log_txn(conn, "crate", tid, coins, note="Bronze Crate coins")
                    result = {"kind": "coins", "amount": coins, "label": f"${fmt(coins)} coins"}
                else:
                    rarity = "Rare" if roll > 0.85 else "Common"
                    cards = conn.execute("SELECT * FROM card_catalog WHERE rarity = ?", (rarity,)).fetchall() or conn.execute("SELECT * FROM card_catalog").fetchall()
                    pick = dict(random.choice(cards))
                    self._award_card_tx(conn, tid, pick["card_id"], 1)
                    self._log_txn(conn, "crate", tid, 0, note=f"Bronze Crate card [{pick['card_id']}]")
                    result = {"kind": "card", "card": pick, "label": f"[{pick['card_id']}] {pick['name']} ({pick['rarity']})"}
            elif crate_id == "K02":
                if roll < 0.45:
                    coins = random.randint(8_000, 45_000)
                    conn.execute("UPDATE users SET balance = balance + ? WHERE telegram_id = ?", (coins, tid))
                    self._log_txn(conn, "crate", tid, coins, note="Prism Crate coins")
                    result = {"kind": "coins", "amount": coins, "label": f"${fmt(coins)} coins"}
                elif roll < 0.60:
                    conn.execute("UPDATE users SET luck_boost_charges = luck_boost_charges + 2, xp = xp + 200 WHERE telegram_id = ?", (tid,))
                    self._log_txn(conn, "crate", tid, 0, note="Prism Crate perk bundle")
                    result = {"kind": "perk", "label": "2× Fortune Charm charges + 200 XP"}
                else:
                    rarity = "Epic" if roll > 0.82 else "Rare"
                    cards = conn.execute("SELECT * FROM card_catalog WHERE rarity = ?", (rarity,)).fetchall() or conn.execute("SELECT * FROM card_catalog").fetchall()
                    pick = dict(random.choice(cards))
                    self._award_card_tx(conn, tid, pick["card_id"], 1)
                    self._log_txn(conn, "crate", tid, 0, note=f"Prism Crate card [{pick['card_id']}]")
                    result = {"kind": "card", "card": pick, "label": f"[{pick['card_id']}] {pick['name']} ({pick['rarity']})"}
            else:  # K03 Mythic Crate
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
                stats = conn.execute(
                    "SELECT COUNT(*), COALESCE(SUM(quantity), 0) FROM user_cards WHERE card_id = ?",
                    (d["card_id"],),
                ).fetchone()
                d["owner_count"] = int(stats[0])
                d["total_supply"] = int(stats[1])
                auc = conn.execute(
                    "SELECT * FROM auctions WHERE card_id = ? AND status = 'open' ORDER BY id DESC LIMIT 1",
                    (d["card_id"],),
                ).fetchone()
                d["active_auction"] = dict(auc) if auc else None
                return d

        return await asyncio.to_thread(_run)

    # --- Auctions (Wizard Publish, Live Escrow Bidding, Close & Award) ---

    def _sync_create_auction(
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
        cid = normalize_card_id(card_id) or card_id.upper()
        ts = self._ts()
        with self._tx() as conn:
            conn.execute(
                """
                INSERT INTO card_catalog (card_id, name, anime, rarity, photo_file_id, description, created_by, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(card_id) DO UPDATE SET
                    name = excluded.name,
                    anime = excluded.anime,
                    rarity = excluded.rarity,
                    photo_file_id = excluded.photo_file_id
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
            auc_id = int(cur.lastrowid)
            return self._load_auction_joined(conn, auc_id)

    async def create_auction(self, **kwargs: Any) -> dict[str, Any]:
        return await asyncio.to_thread(self._sync_create_auction, **kwargs)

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

    def _sync_place_bid(self, auction_id: int, bidder_id: str, amount: int) -> tuple[str, dict[str, Any] | None, dict[str, Any]]:
        """Atomically escrow new bid and refund previous high bidder inside one ACID tx."""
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

            prev_bidder_id = auc["highest_bidder_id"]
            prev_bid = int(auc["current_bid"])
            ts = self._ts()

            # Refund previous high bidder atomically
            if prev_bidder_id and prev_bid > 0:
                conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?", (prev_bid, ts, prev_bidder_id))
                self._log_txn(conn, "auction", prev_bidder_id, prev_bid, note=f"Outbid refund (Lot #{auction_id})")

            # Escrow new bid
            conn.execute("UPDATE users SET balance = balance - ?, updated_at = ? WHERE telegram_id = ?", (amount, ts, bidder_id))
            self._log_txn(conn, "auction", bidder_id, -amount, note=f"Bid escrow Lot #{auction_id} [{auc['card_id']}]")
            conn.execute(
                "UPDATE auctions SET current_bid = ?, highest_bidder_id = ?, bid_count = bid_count + 1 WHERE id = ?",
                (amount, bidder_id, int(auction_id)),
            )
            conn.execute(
                "INSERT INTO auction_bids (auction_id, bidder_id, amount, created_at) VALUES (?, ?, ?, ?)",
                (int(auction_id), bidder_id, amount, ts),
            )
            updated = self._load_auction_joined(conn, auction_id)
            return "ok", updated, {"prev_bidder_id": prev_bidder_id, "prev_bid": prev_bid}

    async def place_bid(self, auction_id: int, bidder_id: str, amount: int) -> tuple[str, dict[str, Any] | None, dict[str, Any]]:
        return await asyncio.to_thread(self._sync_place_bid, auction_id, bidder_id, amount)

    def _sync_close_auction(self, auction_id: int, cancel: bool = False) -> tuple[str, dict[str, Any] | None]:
        with self._tx() as conn:
            auc = conn.execute("SELECT * FROM auctions WHERE id = ?", (int(auction_id),)).fetchone()
            if not auc or auc["status"] != "open":
                return "not_open", self._load_auction_joined(conn, auction_id)
            ts = self._ts()
            winner_id = auc["highest_bidder_id"]
            top_bid = int(auc["current_bid"])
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

    async def close_auction(self, auction_id: int, cancel: bool = False) -> tuple[str, dict[str, Any] | None]:
        return await asyncio.to_thread(self._sync_close_auction, auction_id, cancel)

    # --- Daily Quests ---

    async def get_quests(self, tid: str) -> list[dict[str, Any]]:
        def _run() -> list[dict[str, Any]]:
            today = get_today_ist()
            with self._tx() as conn:
                self._ensure_quests(conn, tid, today)
                rows = conn.execute(
                    "SELECT * FROM user_quests WHERE telegram_id = ? AND quest_date = ? ORDER BY rowid",
                    (tid, today),
                ).fetchall()
                meta = {q["key"]: q for q in QUEST_DEFS}
                out = []
                for r in rows:
                    d = dict(r)
                    m = meta.get(d["quest_key"], {"title": d["quest_key"], "desc": ""})
                    d["title"], d["desc"] = m["title"], m["desc"]
                    out.append(d)
                return out

        return await asyncio.to_thread(_run)

    async def claim_quest(self, tid: str, quest_key: str) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
        def _run() -> tuple[str, dict[str, Any] | None, dict[str, Any] | None]:
            today = get_today_ist()
            with self._tx() as conn:
                q = conn.execute(
                    "SELECT * FROM user_quests WHERE telegram_id = ? AND quest_date = ? AND quest_key = ?",
                    (tid, today, quest_key),
                ).fetchone()
                if not q:
                    return "missing", None, None
                if q["claimed"]:
                    return "claimed", dict(q), None
                if int(q["progress"]) < int(q["target"]):
                    return "incomplete", dict(q), None
                u = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                xp_gain = self._xp_gain_value(u, int(q["reward_xp"]))
                conn.execute("UPDATE user_quests SET claimed = 1 WHERE telegram_id = ? AND quest_date = ? AND quest_key = ?", (tid, today, quest_key))
                conn.execute(
                    "UPDATE users SET balance = balance + ?, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (int(q["reward_coins"]), xp_gain, self._ts(), tid),
                )
                self._log_txn(conn, "quest", tid, int(q["reward_coins"]), note=f"Quest completed ({quest_key})")
                u_new = conn.execute("SELECT * FROM users WHERE telegram_id = ?", (tid,)).fetchone()
                return "ok", dict(q), self._attach_relations(conn, u_new)

        return await asyncio.to_thread(_run)

    # --- Bot Admins & Granular Permissions ---

    async def get_admin_record(self, tid: str) -> dict[str, Any] | None:
        def _run() -> dict[str, Any] | None:
            with self._lock:
                row = self._require_conn().execute(
                    """
                    SELECT a.*, u.name, u.username
                    FROM bot_admins a
                    LEFT JOIN users u ON u.telegram_id = a.telegram_id
                    WHERE a.telegram_id = ?
                    """,
                    (str(tid),),
                ).fetchone()
                return dict(row) if row else None

        return await asyncio.to_thread(_run)

    async def list_admins(self) -> list[dict[str, Any]]:
        def _run() -> list[dict[str, Any]]:
            with self._lock:
                rows = self._require_conn().execute(
                    """
                    SELECT a.*, COALESCE(u.name, 'User ' || a.telegram_id) AS name, u.username
                    FROM bot_admins a
                    LEFT JOIN users u ON u.telegram_id = a.telegram_id
                    ORDER BY a.added_at ASC
                    """
                ).fetchall()
                return [dict(r) for r in rows]

        return await asyncio.to_thread(_run)

    async def add_admin(self, target_id: str, added_by: str) -> dict[str, Any]:
        def _run() -> dict[str, Any]:
            with self._tx() as conn:
                conn.execute(
                    """
                    INSERT INTO bot_admins (telegram_id, perm_auction, perm_gift, perm_notify, perm_stats, added_by, added_at)
                    VALUES (?, 1, 0, 0, 1, ?, ?)
                    ON CONFLICT(telegram_id) DO NOTHING
                    """,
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
                cur = conn.execute("DELETE FROM bot_admins WHERE telegram_id = ?", (str(target_id),))
                return cur.rowcount > 0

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
                nxt = 0 if row[0] else 1
                conn.execute(f"UPDATE bot_admins SET {col} = ? WHERE telegram_id = ?", (nxt, str(target_id)))
                out = conn.execute(
                    "SELECT a.*, COALESCE(u.name, 'User ' || a.telegram_id) AS name, u.username "
                    "FROM bot_admins a LEFT JOIN users u ON u.telegram_id = a.telegram_id WHERE a.telegram_id = ?",
                    (str(target_id),),
                ).fetchone()
                return dict(out) if out else None

        return await asyncio.to_thread(_run)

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
                FROM guild_members gm JOIN users u ON u.telegram_id = gm.telegram_id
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

    # --- Owner Gift, Ledger, Stats, Hot Backup & Group XP ---

    async def grant_gift(self, target_id: str, amount: int) -> dict[str, Any] | None:
        def _run() -> dict[str, Any] | None:
            with self._tx() as conn:
                if not conn.execute("SELECT 1 FROM users WHERE telegram_id = ?", (target_id,)).fetchone():
                    return None
                conn.execute("UPDATE users SET balance = balance + ?, updated_at = ? WHERE telegram_id = ?", (amount, self._ts(), target_id))
                self._log_txn(conn, "gift", target_id, amount, note="Staff gift (0% tax)")
                return dict(conn.execute("SELECT * FROM users WHERE telegram_id = ?", (target_id,)).fetchone())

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
                admins_cnt = int(conn.execute("SELECT COUNT(*) FROM bot_admins").fetchone()[0])
                vault = int(conn.execute("SELECT int_value FROM global_state WHERE key = 'vault'").fetchone()[0])
                db_bytes = self.db_path.stat().st_size if self.db_path.exists() else 0
                wal_path = self.db_path.with_name(self.db_path.name + "-wal")
                if wal_path.exists():
                    db_bytes += wal_path.stat().st_size
                return {
                    "users": int(users_cnt), "total_balance": int(total_bal), "guilds": guilds_cnt,
                    "txns": txns_cnt, "catalog_cards": cards_cnt, "owned_copies": copies_cnt,
                    "open_auctions": open_auc, "admins": admins_cnt, "vault": vault, "db_bytes": db_bytes,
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
                row = self._hydrate_rollover(conn, tid, get_today_ist(), get_week_key_ist())
                xp_gain = self._xp_gain_value(row, CONFIG["XP"]["MSG"])
                conn.execute(
                    "UPDATE users SET daily_msgs = daily_msgs + 1, weekly_msgs = weekly_msgs + 1, xp = xp + ?, updated_at = ? WHERE telegram_id = ?",
                    (xp_gain, self._ts(), tid),
                )
                self._bump_quest(conn, tid, "q_msgs", 1)

        await asyncio.to_thread(_run)


# ============================================================================
# 5. RATE LIMITER, AUTO-DELETE, SESSION STORE & PERMISSIONS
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
    """Track non-game message auto-delete tasks and cancel cleanly on shutdown."""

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
    """In-memory active games, duels, transfers, wizards, and input prompts."""

    cooldown_sec: float = 1.0
    active_mines: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_attacks: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_quizzes: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_transfers: dict[str, dict[str, Any]] = field(default_factory=dict)
    active_guild_invites: dict[str, dict[str, Any]] = field(default_factory=dict)
    auction_wizards: dict[str, dict[str, Any]] = field(default_factory=dict)
    input_prompts: dict[str, dict[str, Any]] = field(default_factory=dict)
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
# 6. TELEGRAM RESILIENCE, AUCTION BROADCAST & NOTIFICATION HELPERS
# ============================================================================

def kb(rows: list[list[InlineKeyboardButton]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(rows)


def btn(label: str, data: str) -> InlineKeyboardButton:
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
    toast: str = "Updated",
    *,
    touch_auto_delete: bool = False,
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
        if touch_auto_delete:
            rt().sessions.auto_delete.touch_query(context.application, update)
        await safe_answer(query, toast)
    except BadRequest as exc:
        low = str(exc).lower()
        if "message is not modified" in low:
            await safe_answer(query, "Already up to date.")
        elif isinstance(msg, Message) and msg.photo and ("there is no caption" in low or "message to edit" in low):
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
        badge = "SOLD"
        title = header("🏆", "Auction Closed · Sold")
    elif closed_reason == "cancelled" or status == "CANCELLED":
        badge = "CANCELLED"
        title = header("✕", "Auction Cancelled")
    elif closed_reason == "unsold" or status == "CLOSED":
        badge = "UNSOLD"
        title = header("⌛", "Auction Closed · Unsold")
    else:
        badge = "LIVE"
        title = header("🔨", "Live Card Auction")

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


def build_auction_markup(auc: dict[str, Any], *, show_back: bool = True, is_manager: bool = False) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    if auc["status"] == "open":
        next_min = calc_next_min_bid(int(auc["current_bid"]), int(auc["starting_bid"]), int(auc["bid_count"]))
        step_10 = max(next_min + 500, int(round(next_min * 1.10 / 100) * 100))
        step_25 = max(step_10 + 500, int(round(next_min * 1.25 / 100) * 100))
        rows.append([
            btn(f"Bid ${fmt(next_min)}", f"auc_bid_{auc['id']}_{next_min}"),
            btn(f"Bid ${fmt(step_10)}", f"auc_bid_{auc['id']}_{step_10}"),
        ])
        rows.append([
            btn(f"Jump ${fmt(step_25)}", f"auc_bid_{auc['id']}_{step_25}"),
            btn("Custom Bid", f"auc_cust_{auc['id']}"),
        ])
        rows.append([btn("↻ Refresh Lot", f"auc_view_{auc['id']}")])
        if is_manager:
            rows.append([
                btn("✓ Close & Award", f"auc_close_{auc['id']}"),
                btn("✕ Cancel Lot", f"auc_cancel_{auc['id']}"),
            ])
    if show_back:
        rows.append([btn("‹ Auctions", "act_auction"), btn("⌂ Menu", "act_home")])
    return kb(rows)


async def publish_auction_to_channel(bot: Any, auc: dict[str, Any]) -> tuple[bool, str]:
    """Post a newly published auction card to AUCTION_CHAT_ID (group or channel)."""
    target_chat = await rt().db.get_auction_chat_id()
    if not target_chat:
        return False, "No AUCTION_CHAT_ID configured"
    caption = format_auction_caption(auc)
    markup = build_auction_markup(auc, show_back=False, is_manager=False)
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
        return True, str(sent.chat_id)
    except Exception as exc:
        rt().log.warning("AUCTION_CHAT_ID post failed (%s): %s", target_chat, exc)
        return False, str(exc)


async def sync_auction_channel_message(bot: Any, auc: dict[str, Any], *, closed_reason: str | None = None) -> None:
    """Update the live AUCTION_CHAT_ID post whenever a bid arrives or the lot closes."""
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
    """Send non-blocking DM alerts to opted-in players (respecting global notify toggle)."""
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
    """Close or cancel an auction, update AUCTION_CHAT_ID, and notify the winner."""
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
            f"<i>The card is now stored inside your /cards collection.</i>",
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
                    text=f"{header('⌛', 'Duel Expired')}\n{MID_BAR}\n<i>{esc(trim_name(duel['p2Name'], 16))} did not respond in time. Balances are safe.</i>",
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
                    text=f"{header('⌛', 'Duel Timed Out')}\n{MID_BAR}\n<i>Both 25% stakes have been refunded due to inactivity.</i>",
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
                        text=f"{header('⌛', 'Transfer Expired')}\n{MID_BAR}\n<i>Ticket <code>#{txn['id']}</code> expired after 2 minutes. Nothing was charged.</i>",
                        parse_mode=ParseMode.HTML,
                    )
                    rt().sessions.auto_delete.schedule(app, txn["chatId"], txn["msgId"])
                except Exception:
                    pass


# ============================================================================
# 7. UI VIEW BUILDERS (ORIGINAL PRISM IDENTITY · CLEAN ENGLISH · ‹ BACK)
# ============================================================================

async def build_home_view(user: dict[str, Any], bot_username: str | None) -> tuple[str, InlineKeyboardMarkup]:
    snap = await rt().db.get_rank_snapshot(user["telegram_id"])
    lv = get_level_info(snap["xp"])
    open_cnt = len(await rt().db.get_open_auctions(limit=20))
    text = (
        f"{header('⬡', 'Aniverse Arena')}\n{TOP_BAR}\n"
        f"Welcome back, <b>{esc(snap['name'])}</b>.\n"
        f"├─ Level   · Lv.{lv['level']} <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"├─ Balance · <code>${fmt(snap['balance'])}</code>  ·  Rank #{snap['global_pos']}\n"
        f"├─ Cards   · <code>{snap['card_unique']}</code> unique ({snap['card_total']} total)\n"
        f"├─ Streak  · 🔥 <code>{snap['checkin_streak']}</code> day(s)\n"
        f"└─ Record  · {snap['wins']}W / {snap['losses']}L\n"
        f"{MID_BAR}\n"
        "▸ <b>Quick Actions</b>\n"
        "<code>/checkin</code> · <code>/bal</code> · <code>/quests</code> · <code>/cards</code>\n"
        "<code>/auction</code> · <code>/store</code> · <code>/guild</code> · <code>/history</code>\n"
        "<code>/dice</code> · <code>/jackpot</code> · <code>/quiz</code> · <code>/bid</code> · <code>/attack</code>"
    )
    rows: list[list[InlineKeyboardButton]] = [
        [btn("👤 Profile", "act_rank"), btn("🃏 My Cards", "act_cards_ALL_0")],
        [btn("🎁 Check-in", "act_checkin"), btn("📜 Quests", "act_quests")],
        [btn(f"🔨 Auctions ({open_cnt})", "act_auction"), btn("🛍️ Store", "act_store")],
        [btn("💰 Wallet", "act_bal"), btn("🏆 Rankings", "act_lb")],
        [btn("📖 Guide", "act_guide"), btn(f"🔔 Alerts: {'ON' if snap['notify_opt_in'] else 'OFF'}", "act_toggle_notify")],
    ]
    if await has_perm(user["telegram_id"], "auction") or rt().settings.is_owner(user["telegram_id"]):
        rows.append([btn("⚙️ Admin & Staff Panel", "adm_home")])
    if bot_username:
        rows.append([
            InlineKeyboardButton("🛡️ Guild DM", url=f"https://t.me/{bot_username}?start=guild"),
            InlineKeyboardButton("+ Add to Group", url=f"https://t.me/{bot_username}?startgroup=true"),
        ])
    return text, kb(rows)


async def build_rank_view(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    u = await rt().db.get_rank_snapshot(tid)
    lv = get_level_info(u["xp"])
    uname = f"@{esc(u['username'])}" if u.get("username") else "Not set"
    xp_boost = "Active (2×)" if float(u.get("xp_boost_until") or 0) > time.time() else "Off"
    text = (
        f"{wrap_frame(u['name'], u.get('equipped_frame'))}\n{TOP_BAR}\n"
        f"├─ ID      · <code>{u['telegram_id']}</code>  ·  {uname}\n"
        f"├─ Title   · {esc(get_display_title(u.get('equipped_title')))}\n"
        f"├─ Aura    · {esc(get_display_aura(u.get('equipped_aura')))}\n"
        f"└─ Rank    · #{u['global_pos']} / {u['total_users']}\n{MID_BAR}\n"
        f"├─ Balance · <code>${fmt(u['balance'])}</code>\n"
        f"├─ Cards   · <code>{u['card_unique']}</code> unique · <code>{u['card_total']}</code> total\n"
        f"├─ Streak  · 🔥 <code>{u['checkin_streak']}</code>d (Shields: {u['streak_shields']})\n"
        f"├─ Mines   · {format_win_rate(u['bid_wins'], u['bid_losses'])}\n"
        f"└─ Duels   · {format_win_rate(u['attack_wins'], u['attack_losses'])}\n{MID_BAR}\n"
        f"▸ Level <b>Lv.{lv['level']}</b> <i>({fmt(lv['currentXp'])}/{fmt(lv['neededXp'])} XP)</i>\n"
        f"  {build_progress_bar(lv['currentXp'], lv['neededXp'])}\n"
        f"▸ XP Boost · {xp_boost}  ·  Charms · {u['luck_boost_charges']}\n"
        f"▸ Activity · Today <code>{u['today_msgs']}</code> msgs · Week <code>{u['weekly_msgs_cur']}</code>"
    )
    markup = kb([
        [btn(f"🃏 Cards ({u['card_total']})", f"rcards_{tid}_ALL_0"), btn("📜 Ledger", "act_history")],
        [btn("🛍️ Store", "act_store"), btn("↻ Refresh", f"ref_rank_{tid}")],
        back_row("act_home"),
    ])
    return text, markup


async def build_wallet_view(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    u = await rt().db.get_rank_snapshot(tid)
    vault = await rt().db.get_vault()
    text = (
        f"{header('💰', 'Wallet & Quotas')}\n{TOP_BAR}\n"
        f"├─ Balance · <code>${fmt(u['balance'])}</code>\n"
        f"├─ Streak  · 🔥 <code>{u['checkin_streak']}</code>d ({'Claimed' if u['daily_checked_in'] else 'Ready'})\n"
        f"├─ Alerts  · {'ON' if u['notify_opt_in'] else 'OFF'}\n"
        f"└─ Vault   · <code>${fmt(vault)}</code>\n{MID_BAR}\n"
        f"▸ <b>Daily Attempts Left</b> <i>(resets in {get_time_until_midnight_ist()})</i>\n"
        f"├─ Dice    · <code>{max(0, CONFIG['DICE_DAILY_LIMIT'] - u['daily_dice_used'])}/{CONFIG['DICE_DAILY_LIMIT']}</code>\n"
        f"├─ Jackpot · <code>{max(0, CONFIG['JACKPOT_DAILY_LIMIT'] - u['daily_jackpot_used'])}/{CONFIG['JACKPOT_DAILY_LIMIT']}</code>\n"
        f"├─ Quiz    · <code>{max(0, CONFIG['QUIZ_DAILY_LIMIT'] - u['daily_quiz_used'])}/{CONFIG['QUIZ_DAILY_LIMIT']}</code>\n"
        f"└─ Duels   · <code>{max(0, CONFIG['ATTACK_DAILY_LIMIT'] - u['daily_attack_used'])}/{CONFIG['ATTACK_DAILY_LIMIT']}</code>"
    )
    return text, kb([
        [btn("🎁 Check-in", "act_checkin"), btn("📜 History", "act_history")],
        [btn("📜 Quests", "act_quests"), btn("↻ Refresh", "act_bal")],
        back_row("act_home"),
    ])


async def build_history_view(tid: str, name: str) -> tuple[str, InlineKeyboardMarkup]:
    rows = await rt().db.get_user_transactions(tid, limit=8)
    if not rows:
        body = "<i>No transactions recorded yet.</i>"
    else:
        body = "\n".join(
            f"{LEDGER_ICONS.get(r['kind'], '•')} <code>{('+$' + fmt(r['amount'])) if r['amount'] >= 0 else ('-$' + fmt(abs(r['amount'])))}</code> · {esc(r['note'])}\n   <i>{r['txn_ref']} · {r['created_at']}</i>"
            for r in rows
        )
    text = f"{header('📜', 'Transaction Ledger')}\n{TOP_BAR}\n<i>{esc(trim_name(name, 16))} · Last 8 SQLite entries</i>\n{MID_BAR}\n{body}"
    return text, kb([[btn("💰 Wallet", "act_bal"), btn("↻ Refresh", "act_history")], back_row("act_home")])


async def build_quests_view(tid: str) -> tuple[str, InlineKeyboardMarkup]:
    quests = await rt().db.get_quests(tid)
    lines: list[str] = []
    rows: list[list[InlineKeyboardButton]] = []
    for q in quests:
        done = int(q["progress"]) >= int(q["target"])
        state = "✅ Claimed" if q["claimed"] else ("🎁 Ready" if done else f"{q['progress']}/{q['target']}")
        lines.append(
            f"▸ <b>{esc(q['title'])}</b> — <code>{state}</code>\n"
            f"   <i>{esc(q['desc'])}</i> · +${fmt(q['reward_coins'])} · +{q['reward_xp']} XP"
        )
        if done and not q["claimed"]:
            rows.append([btn(f"🎁 Claim: {q['title']} (+${fmt(q['reward_coins'])})", f"qst_claim_{q['quest_key']}")])
    rows.append([btn("↻ Refresh", "act_quests")])
    rows.append(back_row("act_home"))
    text = f"{header('📜', 'Daily Quests')}\n{TOP_BAR}\n<i>Resets in {get_time_until_midnight_ist()} (12:00 AM IST)</i>\n{MID_BAR}\n" + "\n\n".join(lines)
    return text, kb(rows)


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
        f"<i>Page {data['page'] + 1}/{data['total_pages']} · Tap /cardinfo &lt;ID&gt; for full artwork</i>"
    )
    filters_row1 = [btn(f"{'• ' if rarity == 'ALL' else ''}All", f"{cb_prefix}_ALL_0"),
                    btn(f"{'• ' if rarity == 'Rare' else ''}Rare", f"{cb_prefix}_Rare_0"),
                    btn(f"{'• ' if rarity == 'Epic' else ''}Epic", f"{cb_prefix}_Epic_0")]
    filters_row2 = [btn(f"{'• ' if rarity == 'Legendary' else ''}Legend", f"{cb_prefix}_Legendary_0"),
                    btn(f"{'• ' if rarity == 'Mythic' else ''}Mythic", f"{cb_prefix}_Mythic_0"),
                    btn(f"{'• ' if rarity == 'Common' else ''}Common", f"{cb_prefix}_Common_0")]
    rows: list[list[InlineKeyboardButton]] = [filters_row1, filters_row2]
    if data["rows"]:
        info_btns = [btn(f"View {r['card_id']}", f"cinfo_{r['card_id']}") for r in data["rows"][:3]]
        rows.append(info_btns)
        if len(data["rows"]) > 3:
            rows.append([btn(f"View {r['card_id']}", f"cinfo_{r['card_id']}") for r in data["rows"][3:6]])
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
        rows.append([btn(f"🔨 Bid on Lot #{auc['id']}", f"auc_view_{auc['id']}")])
    rows.append([btn("‹ Back to Cards", back_to), btn("⌂ Menu", "act_home")])
    return text, kb(rows)


async def build_auction_hub_view(user_id: str) -> tuple[str, InlineKeyboardMarkup]:
    lots = await rt().db.get_open_auctions(limit=10)
    can_manage = await has_perm(user_id, "auction")
    if not lots:
        body = "<i>No live card auctions right now. Opt in to /notify to receive instant alerts when a new drop goes live!</i>"
    else:
        body = "\n\n".join(
            f"▸ Lot <code>#{l['id']}</code> · <b>{esc(l['card_name'])}</b> <code>[{esc(l['card_id'])}]</code>\n"
            f"   {format_card_rarity(l['card_rarity'])} · Bid <code>${fmt(l['current_bid'] or l['starting_bid'])}</code> · "
            f"<i>{format_duration_left(l['ends_at_ts'])}</i>"
            for l in lots
        )
    text = f"{header('🔨', 'Auction Hall')}\n{TOP_BAR}\n{body}"
    rows: list[list[InlineKeyboardButton]] = []
    for l in lots[:6]:
        rows.append([btn(f"Lot #{l['id']} · [{l['card_id']}] {trim_name(l['card_name'], 14)} · ${fmt(l['current_bid'] or l['starting_bid'])}", f"auc_view_{l['id']}")])
    if can_manage:
        rows.append([btn("➕ Upload New Auction (4-Step)", "wiz_start")])
    rows.append([btn("🃏 My Cards", "act_cards_ALL_0"), btn("↻ Refresh", "act_auction")])
    rows.append(back_row("act_home"))
    return text, kb(rows)


def build_store_home_view(u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    inv = u.get("inventory", {})
    crate_cnt = sum(inv.get(cid, 0) for cid in ("K01", "K02", "K03"))
    text = (
        f"{header('🛍️', 'Prism Store')}\n{TOP_BAR}\n"
        f"├─ Balance · <code>${fmt(u['balance'])}</code>\n"
        f"├─ Title   · {esc(get_display_title(u.get('equipped_title')))}\n"
        f"├─ Aura    · {esc(get_display_aura(u.get('equipped_aura')))}\n"
        f"└─ Crates  · <code>{crate_cnt}</code> unopened  ·  Shields: <code>{u['streak_shields']}</code>\n{MID_BAR}\n"
        "<i>Choose a category to browse:</i>"
    )
    return text, kb([
        [btn("👑 Titles (10)", "st_cat_titles"), btn("🖼️ Frames (5)", "st_cat_frames")],
        [btn("🌀 Auras (5)", "st_cat_auras"), btn("⚡ Artifacts (5)", "st_cat_artifacts")],
        [btn("🎟️ Passes (4)", "st_cat_passes"), btn("🧪 Boosters (4)", "st_cat_boosters")],
        [btn("🎁 Mystery Crates (3)", "st_cat_crates")],
        [btn("👤 Profile", "act_rank"), btn("‹ Menu", "act_home")],
    ])


def build_store_cat_view(cat_key: str, u: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    cat = STORE_CATEGORIES.get(cat_key, STORE_CATEGORIES["titles"])
    items = STORE_ITEMS.get(cat_key, ())
    owned_titles = set(u.get("owned_titles", []))
    inv = u.get("inventory", {})
    rows: list[list[InlineKeyboardButton]] = []
    for it in items:
        iid = it["id"]
        if cat_key == "titles":
            tag = "EQUIPPED" if u.get("equipped_title") == iid else ("OWNED" if iid in owned_titles else f"${fmt(it['price'])}")
        elif cat_key == "frames":
            tag = "EQUIPPED" if u.get("equipped_frame") == iid else ("OWNED" if inv.get(iid, 0) > 0 else f"${fmt(it['price'])}")
        elif cat_key == "auras":
            tag = "EQUIPPED" if u.get("equipped_aura") == iid else ("OWNED" if inv.get(iid, 0) > 0 else f"${fmt(it['price'])}")
        elif cat_key == "crates":
            cnt = inv.get(iid, 0)
            tag = f"x{cnt} | ${fmt(it['price'])}" if cnt > 0 else f"${fmt(it['price'])}"
        elif cat_key == "boosters":
            tag = f"${fmt(it['price'])}"
        else:
            tag = "OWNED" if inv.get(iid, 0) > 0 else f"${fmt(it['price'])}"
        rows.append([btn(f"{it['emoji']} {it['name']} — {tag}", f"st_itm_{cat_key}_{iid}")])
    rows.append([btn("‹ Store", "st_home"), btn("↻ Refresh", f"st_cat_{cat_key}")])
    return (
        f"{header(cat['icon'], cat['title'])}\n{TOP_BAR}\n"
        f"Balance · <code>${fmt(u['balance'])}</code>\n"
        f"<i>{esc(cat['subtitle'])}</i>",
        kb(rows),
    )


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
    if cat_key == "crates":
        status = f"Owned: {qty} unopened" if qty > 0 else "Ready to purchase"
    elif cat_key == "boosters":
        status = "Repeatable Perk"
    else:
        status = "Equipped" if equipped else ("Owned" if owned else "Locked")

    text = (
        f"{header(item['emoji'], item['name'])}\n{TOP_BAR}\n"
        f"├─ Tier    · <code>{esc(item['tier'])}</code>\n"
        f"├─ Price   · <code>${fmt(item['price'])}</code>\n"
        f"├─ Status  · <b>{status}</b>\n"
        f"└─ Balance · <code>${fmt(u['balance'])}</code>\n{MID_BAR}\n"
        f"<i>{esc(item['desc'])}</i>"
    )
    rows: list[list[InlineKeyboardButton]] = []
    if cat_key == "crates":
        if qty > 0:
            rows.append([btn(f"🎲 Open Crate ({qty} left)", f"st_open_{item_id}")])
        rows.append([btn(f"💳 Buy 1 · ${fmt(item['price'])}", f"st_buy_crates_{item_id}")])
    elif cat_key == "boosters":
        rows.append([btn(f"💳 Buy & Activate · ${fmt(item['price'])}", f"st_buy_boosters_{item_id}")])
    elif is_equippable and owned and not equipped:
        rows.append([btn("⚡ Equip Now", f"st_eq_{cat_key}_{item_id}")])
    elif not owned:
        rows.append([btn(f"💳 Purchase · ${fmt(item['price'])}", f"st_buy_{cat_key}_{item_id}")])
    rows.append([btn(f"‹ {cat['title']}", f"st_cat_{cat_key}"), btn("‹ Store", "st_home")])
    return text, kb(rows)


async def build_leaderboard_view(page_num: int, caller_id: str | None) -> tuple[str, InlineKeyboardMarkup]:
    page = page_num if page_num in (1, 2, 3) else 1
    data = await rt().db.get_leaderboard(page, caller_id)
    markup = kb([
        [
            btn(f"{'• ' if page == 1 else ''}💰 Rich", "lb_p_1"),
            btn(f"{'• ' if page == 2 else ''}🛡️ Guilds", "lb_p_2"),
            btn(f"{'• ' if page == 3 else ''}⚡ Level", "lb_p_3"),
        ],
        [btn("‹ Prev", f"lb_p_{3 if page == 1 else page - 1}"), btn(f"{page}/3", f"lb_p_{page}"), btn("Next ›", f"lb_p_{1 if page == 3 else page + 1}")],
        back_row("act_home"),
    ])
    ts = get_timestamp_ist()
    if page == 1:
        lines = [f"{rank_badge(i)} <b>{esc(trim_name(r['name'], 16))}</b> · <code>${fmt(r['balance'])}</code>" for i, r in enumerate(data["rows"])] or ["<i>No players yet.</i>"]
        text = f"{header('💰', 'Richest Players')}\n{TOP_BAR}\n" + "\n".join(lines) + f"\n{MID_BAR}\nYour Rank · #{data['my_pos'] or '—'} / {data['total_users']} (<code>${fmt(data['my_val'])}</code>)\nVault · <code>${fmt(data['vault'])}</code>\n<i>{ts}</i>"
    elif page == 2:
        lines = [
            f"{rank_badge(i)} {r['emoji']} <b>{esc(trim_name(r['name'], 14))}</b> <i>({find_guild_title(r['guild_title_id'])['name']})</i>\n   {r['member_count']}/{CONFIG['GUILD_MAX_MEMBERS']} members · <code>${fmt(r['combined_balance'])}</code>"
            for i, r in enumerate(data["rows"])
        ] or ["<i>No guilds founded yet.</i>"]
        text = f"{header('🛡️', 'Top Guilds')}\n{TOP_BAR}\n" + "\n".join(lines) + f"\n{MID_BAR}\nYour Guild · {'#' + str(data['my_pos']) + ' / ' + str(data['total_guilds']) if data['my_pos'] else 'None'}\n<i>{ts}</i>"
    else:
        lines = [f"{rank_badge(i)} <b>{esc(trim_name(r['name'], 14))}</b> · <b>Lv.{get_level_info(r['xp'])['level']}</b> <i>({fmt(r['xp'])} XP)</i>" for i, r in enumerate(data["rows"])] or ["<i>No players yet.</i>"]
        text = f"{header('⚡', 'Level Leaders')}\n{TOP_BAR}\n" + "\n".join(lines) + f"\n{MID_BAR}\nYour Rank · #{data['my_pos'] or '—'} / {data['total_users']} (<code>{fmt(data['my_val'])} XP</code>)\n<i>{ts}</i>"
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
            "▸ <code>/quests</code> — complete daily milestones for bonus cash\n"
            "▸ <code>/history</code> — inspect your verified SQLite ledger\n"
            "▸ <code>/notify</code> — toggle live auction & event alerts"
        ),
        2: (
            f"{header('🎲', 'Guide · Arena Games')}\n{TOP_BAR}\n"
            f"▸ <code>/dice 1000</code> — 1x–6x multiplier ({CONFIG['DICE_DAILY_LIMIT']}/day)\n"
            f"▸ <code>/jackpot</code> — 3/3 = $50k · 2/3 = $20k ({CONFIG['JACKPOT_DAILY_LIMIT']}/day)\n"
            f"▸ <code>/quiz [easy|medium|hard] [bet]</code> — 2x / 3x / 4x\n"
            f"▸ <code>/bid [bet] [easy|medium|hard]</code> — 3×3 Mines ($1k–$100k)\n"
            "▸ <code>/attack @user</code> — 5-round PvP duel, winner steals 25%"
        ),
        3: (
            f"{header('🃏', 'Guide · Cards & Auctions')}\n{TOP_BAR}\n"
            "▸ <code>/cards</code> (<code>/mycards</code>) — filter & browse your collection\n"
            "▸ <code>/cardinfo A1</code> — card specs, supply & live auction\n"
            "▸ <code>/auction</code> — browse & bid on active lots with escrow\n"
            "▸ <code>/bidcard &lt;lot&gt; &lt;amount&gt;</code> — quick manual bid\n"
            "▸ <code>/store</code> — open Mystery Crates for exclusive drops\n"
            "▸ <code>/trade</code> — player card trading (Coming Soon)"
        ),
        4: (
            f"{header('🛡️', 'Guide · Guilds & Transfers')}\n{TOP_BAR}\n"
            f"▸ <code>/transfer @user [amount]</code> — 5% tax to global vault\n"
            f"▸ <code>/guild create Name</code> — ${fmt(CONFIG['GUILD_CREATE_COST'])}, up to {CONFIG['GUILD_MAX_MEMBERS']} members\n"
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
        rows.append([btn("⚙️ Manage Roles", f"gld_roles_{gid}_0"), btn("🗑️ Disband", f"gld_disband_{gid}")])
    else:
        rows.append([btn("🚪 Leave Guild", f"gld_leave_{gid}")])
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
                    pair.append(btn(f"Buy {t['emoji']} ${fmt(t['price'])}", f"gld_buytitle_{g['id']}_{t['id']}"))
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
                btn(f"↓ Demote" if m["role"] == "vice" else "⚡ Vice", f"gld_vice_{g['id']}_{m['telegram_id']}_{p}"),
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
    rows: list[list[InlineKeyboardButton]] = []
    for r in range(3):
        rows.append([
            btn("💎" if (r * 3 + c) in game["opened"] else ("💥" if reveal and (r * 3 + c) in game["bombs"] else "⬜"), f"bid_c_{game['id']}_{r * 3 + c}")
            for c in range(3)
        ])
    if not reveal:
        rows.append([btn(f"💸 Cash Out · ${fmt(payout)}", f"bid_out_{game['id']}")])
    return text, kb(rows)


def build_attack_board(duel: dict[str, Any]) -> str:
    is_ot = duel["round"] > 5
    p1_s, p2_s = esc(trim_name(duel["p1Name"], 11)), esc(trim_name(duel["p2Name"], 11))
    title = header("⚡", f"Overtime R{duel['round']}") if is_ot else header("⚔️", f"Duel Round {duel['round']}/5")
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
        rows.append([btn("➕ Upload Auction Card", "wiz_start"), btn("🔨 Manage Lots", "adm_lots")])
    if is_owner:
        rows.append([btn("👮 Manage Admins & Perms", "adm_admins")])
        rows.append([btn("📢 Set Auction Chat ID", "adm_setchat"), btn(f"🔔 Alerts: {'ON' if notify_on else 'OFF'}", "adm_tognotify")])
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
            f"   " + " · ".join(f"{'✅' if a[f'perm_{p}'] else '▫️'}{p}" for p in ADMIN_PERMS)
            for a in admins
        )
    rows = [[btn(f"Configure {trim_name(a['name'], 14)}", f"adm_edit_{a['telegram_id']}")] for a in admins[:10]]
    rows.append([btn("➕ Add Admin (ID / @user)", "adm_addprompt")])
    rows.append(back_row("adm_home", "‹ Back to Admin"))
    return f"{header('👮', 'Bot Admins & Permissions')}\n{TOP_BAR}\n{body}", kb(rows)


def build_admin_detail_view(admin: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    tid = admin["telegram_id"]
    uname = f"@{esc(admin['username'])}" if admin.get("username") else "No username"
    text = (
        f"{header('👮', admin['name'])}\n{TOP_BAR}\n"
        f"├─ ID   · <code>{tid}</code>\n"
        f"└─ User · {uname}\n{MID_BAR}\n"
        "<i>Tap a permission below to toggle access live:</i>"
    )
    rows = [
        [
            btn(f"{'✅' if admin['perm_auction'] else '▫️'} auction", f"adm_perm_{tid}_auction"),
            btn(f"{'✅' if admin['perm_gift'] else '▫️'} gift", f"adm_perm_{tid}_gift"),
        ],
        [
            btn(f"{'✅' if admin['perm_notify'] else '▫️'} notify", f"adm_perm_{tid}_notify"),
            btn(f"{'✅' if admin['perm_stats'] else '▫️'} stats", f"adm_perm_{tid}_stats"),
        ],
        [btn("🗑️ Remove Admin", f"adm_del_{tid}")],
        back_row("adm_admins", "‹ Back to Admins"),
    ]
    return text, kb(rows)


def build_wizard_step_view(wiz: dict[str, Any]) -> tuple[str, InlineKeyboardMarkup]:
    """Render Steps 1–4 and final Preview of the Auction Upload Wizard."""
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
            "Now send the <b>card name</b> (optional anime/tag after <code>|</code>):\n"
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
            "Tap a rarity & duration below, or type a custom starting bid (e.g. <code>25000</code>), then tap <b>Preview</b>."
        )
        rows = [
            [btn(f"{'• ' if rarity == r else ''}{RARITY_SHORT[r]} {r}", f"wiz_rar_{r}") for r in AUCTION_RARITIES[:2]],
            [btn(f"{'• ' if rarity == r else ''}{RARITY_SHORT[r]} {r}", f"wiz_rar_{r}") for r in AUCTION_RARITIES[2:]],
            [btn(f"{'• ' if dur_key == k else ''}{DURATION_PRESETS[k][0]}", f"wiz_dur_{k}") for k in ("1h", "6h", "24h", "0")],
            [btn("✓ Preview Lot", "wiz_preview")],
            [btn("‹ Back", "wiz_back_3"), btn("✕ Cancel", "wiz_cancel")],
        ]
        return text, kb(rows)

    # Preview step (step == 5)
    dur_label = DURATION_PRESETS[wiz.get("duration_key", "6h")][0]
    text = (
        f"{header('👁️', 'Auction Preview')}\n{MID_BAR}\n"
        f"⬡ <b>{esc(wiz['name'])}</b>  <code>[{esc(wiz['card_id'])}]</code>\n"
        f"├─ Rarity    · {format_card_rarity(wiz['rarity'])}\n"
        f"├─ Series    · {esc(wiz['anime'])}\n"
        f"├─ Start Bid · <code>${fmt(wiz['starting_bid'])}</code>\n"
        f"└─ Duration  · <b>{dur_label}</b>\n{MID_BAR}\n"
        "<i>Publishing will store the card in SQLite, post it to AUCTION_CHAT_ID, and notify opted-in collectors.</i>"
    )
    return text, kb([
        [btn("🚀 Publish Auction", "wiz_publish")],
        [btn("‹ Back to Edit", "wiz_back_4"), btn("✕ Cancel", "wiz_cancel")],
    ])


# ============================================================================
# 8. COMMAND HANDLERS & INTERACTIVE MESSAGE ROUTER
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
                    chat_id=msg.chat_id, photo=photos.photos[0][-1].file_id,
                    caption=text, parse_mode=ParseMode.HTML, reply_markup=markup, reply_to_message_id=reply_id,
                )
            )
            rt().sessions.auto_delete.track(context.application, sent)
            return
    except Exception:
        pass
    await safe_reply(update, context, text, markup, auto_delete=True)


async def send_card_info_msg(update: Update, context: ContextTypes.DEFAULT_TYPE, raw_card_id: str, *, back_to: str = "act_cards_ALL_0") -> None:
    card = await rt().db.get_card_info(raw_card_id)
    if not card:
        await safe_reply(update, context, f"✕ No card found with ID <code>{esc(raw_card_id)}</code>.", kb([back_row("act_cards_ALL_0", "‹ My Cards")]), auto_delete=True)
        return
    text, markup = build_card_info_view(card, back_to=back_to)
    msg = update.effective_message
    if card.get("photo_file_id") and msg is not None:
        try:
            await with_retry(
                lambda: context.bot.send_photo(
                    chat_id=msg.chat_id, photo=card["photo_file_id"],
                    caption=text, parse_mode=ParseMode.HTML, reply_markup=markup,
                )
            )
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
        await safe_reply(update, context, f"{header('🛡️', 'Guild Hall')}\n{TOP_BAR}\nCreate one with <code>/guild create Name</code> (<code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>).", kb([back_row("act_home")]), auto_delete=True)
        return
    text, markup = await build_home_view(u, context.bot.username)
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
        await safe_reply(update, context, "✕ That player is not registered yet.", auto_delete=True)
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


async def cmd_quests(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = await build_quests_view(u["telegram_id"])
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_cards(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    arg = (context.args[0] if context.args else "ALL").strip().capitalize()
    rarity = arg if arg in RARITY_ORDER else "ALL"
    text, markup = await build_cards_view(u["telegram_id"], u["name"], rarity=rarity, page=0)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_cardinfo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await rt().db.get_user(update.effective_user)
    if not context.args:
        await safe_reply(update, context, "Usage: <code>/cardinfo &lt;CARD_ID&gt;</code>  (example: <code>/cardinfo E01</code>)", auto_delete=True)
        return
    await send_card_info_msg(update, context, context.args[0])


async def cmd_notify(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    enabled = await rt().db.toggle_user_notify(u["telegram_id"])
    state = "enabled" if enabled else "paused"
    await safe_reply(
        update, context,
        f"{header('🔔', 'Auction Alerts')}\n{TOP_BAR}\nDM notifications for new auctions & updates are now <b>{state.upper()}</b>.",
        kb([[btn(f"Toggle ({'ON' if enabled else 'OFF'})", "act_toggle_notify")], back_row("act_home")]),
        auto_delete=True,
    )


async def cmd_auction(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    sub = (context.args[0] if context.args else "").lower()
    if sub == "upload":
        if not await has_perm(u["telegram_id"], "auction"):
            await safe_reply(update, context, "✕ You do not have <code>auction</code> permission.", auto_delete=True)
            return
        wiz = {"step": 1, "photo_file_id": None, "name": "", "anime": "Exclusive Drop", "card_id": "", "rarity": "Epic", "starting_bid": 10_000, "duration_key": "6h", "updated_at": time.monotonic()}
        rt().sessions.auction_wizards[u["telegram_id"]] = wiz
        text, markup = build_wizard_step_view(wiz)
        await safe_reply(update, context, text, markup)
        return
    text, markup = await build_auction_hub_view(u["telegram_id"])
    await safe_reply(update, context, text, markup, auto_delete=True)


async def _execute_auction_bid_flow(update: Update, context: ContextTypes.DEFAULT_TYPE, auction_id: int, amount: int) -> tuple[bool, str]:
    tid = str(update.effective_user.id)
    status, auc, meta = await rt().db.place_bid(auction_id, tid, amount)
    if status == "closed":
        return False, "This auction has already ended."
    if status == "expired":
        await finalize_auction(context.bot, auction_id)
        return False, "Auction time ran out and it has now closed."
    if status == "already_top":
        return False, "You are already the highest bidder!"
    if status == "too_low":
        return False, f"Minimum valid bid is ${fmt(meta['min_bid'])}."
    if status == "low_balance":
        return False, f"Insufficient balance (${fmt(meta['balance'])})."
    if status == "ok" and auc:
        await sync_auction_channel_message(context.bot, auc)
        prev_id = meta.get("prev_bidder_id")
        if prev_id and prev_id != tid:
            await safe_dm(
                context.bot,
                prev_id,
                f"{header('⚡', 'Outbid Alert')}\n{MID_BAR}\n"
                f"Someone outbid you on Lot <code>#{auc['id']}</code> (<b>{esc(auc['card_name'])}</b>).\n"
                f"├─ Refunded · <code>+${fmt(meta['prev_bid'])}</code>\n"
                f"└─ New Bid  · <code>${fmt(auc['current_bid'])}</code>",
                kb([[btn(f"🔨 Counter-Bid Lot #{auc['id']}", f"auc_view_{auc['id']}")]]),
            )
        return True, f"Bid placed: ${fmt(amount)}!"
    return False, "Unable to place bid."


async def cmd_bidcard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    await rt().db.get_user(update.effective_user)
    args = context.args or []
    if len(args) != 2 or not args[0].isdigit():
        await safe_reply(update, context, "Usage: <code>/bidcard &lt;lot_number&gt; &lt;amount&gt;</code>", auto_delete=True)
        return
    amt = is_valid_int_amount(args[1])
    if amt is None:
        await safe_reply(update, context, "✕ Enter a valid whole-number bid amount.", auto_delete=True)
        return
    ok, msg_txt = await _execute_auction_bid_flow(update, context, int(args[0]), amt)
    await safe_reply(update, context, f"{'✅' if ok else '✕'} {esc(msg_txt)}", kb([[btn("🔨 Open Auctions", "act_auction")]]), auto_delete=True)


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
    ok, u, reward, streak_bonus, shield_used = await rt().db.claim_checkin(tg_user)
    next_in = get_time_until_midnight_ist()
    lv = get_level_info(u["xp"])
    if not ok:
        text = (
            f"{header('⏳', 'Already Claimed')}\n{TOP_BAR}\n"
            f"├─ Streak  · 🔥 <code>{u['checkin_streak']}</code> day(s)\n"
            f"├─ Balance · <code>${fmt(u['balance'])}</code>\n"
            f"└─ Reset   · <code>{next_in}</code> (12:00 AM IST)"
        )
        return False, text, kb([[btn("💰 Wallet", "act_bal"), btn("📜 Quests", "act_quests")], back_row("act_home")]), next_in
    shield_line = "\n🛡️ <i>A Streak Shield saved your streak!</i>" if shield_used else ""
    text = (
        f"{header('🎁', 'Daily Check-in')}\n{TOP_BAR}\n"
        f"├─ Base    · <code>+${fmt(CONFIG['CHECKIN_REWARD'])}</code>\n"
        f"├─ Streak  · 🔥 <code>{u['checkin_streak']}d</code> (<code>+${fmt(streak_bonus)}</code>)\n"
        f"├─ Total   · <b>+${fmt(reward)}</b> &amp; XP\n"
        f"└─ Balance · <code>${fmt(u['balance'])}</code> · Lv.{lv['level']}{shield_line}\n{MID_BAR}\n"
        f"  {build_progress_bar(lv['currentXp'], lv['neededXp'])}\n"
        f"<i>Next check-in available in {next_in}.</i>"
    )
    return True, text, kb([[btn("💰 Wallet", "act_bal"), btn("📜 Quests", "act_quests")], back_row("act_home")]), next_in


async def cmd_checkin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    _, text, markup, _ = await _do_checkin(update.effective_user)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_guide(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not rt().sessions.command_limiter.allow(str(update.effective_user.id)):
        return
    arg = (context.args[0] if context.args else "").lower()
    page = 2 if arg in ("2", "games") else (3 if arg in ("3", "cards", "auction") else (4 if arg in ("4", "guild", "rules") else 1))
    text, markup = build_guide_view(page)
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_dice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    tid = str(update.effective_user.id)
    lock_key = f"dice_{tid}"
    if lock_key in rt().sessions.active_locks:
        await safe_reply(update, context, "⏳ Wait for your current dice roll to finish.")
        return
    amount = is_valid_int_amount(context.args[0]) if context.args else None
    if amount is None or amount < CONFIG["DICE_MIN_BET"]:
        await safe_reply(update, context, f"{header('🎲', 'Dice Multiplier')}\n{TOP_BAR}\nUsage: <code>/dice 1000</code> · Minimum: <code>${fmt(CONFIG['DICE_MIN_BET'])}</code>")
        return
    await rt().db.get_user(update.effective_user)
    status, u = await rt().db.try_start_dice(tid, amount)
    if status == "limit":
        await safe_reply(update, context, f"🚫 Daily dice limit reached (0/{CONFIG['DICE_DAILY_LIMIT']}). Resets in <code>{get_time_until_midnight_ist()}</code>.")
        return
    if status == "balance":
        await safe_reply(update, context, f"✕ Insufficient balance. Current: <code>${fmt(u['balance'])}</code>")
        return
    rt().sessions.active_locks.add(lock_key)
    try:
        dice_msg = await context.bot.send_dice(chat_id=update.effective_chat.id, reply_to_message_id=update.effective_message.message_id)
        rolled = dice_msg.dice.value if dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(3.0)
        final, charm = await rt().db.settle_dice(tid, amount, rolled)
        left = max(0, CONFIG["DICE_DAILY_LIMIT"] - final["daily_dice_used"])
        charm_txt = f"\n🍀 Fortune Charm bonus: <code>+${fmt(charm)}</code>" if charm else ""
        await safe_reply(
            update, context,
            f"{header('🎲', f'Dice Result · {rolled}x')}\n{MID_BAR}\n"
            f"Bet <code>${fmt(amount)}</code> → Payout <code>${fmt(amount * rolled)}</code>{charm_txt}\n"
            f"Balance <code>${fmt(final['balance'])}</code> · Left <code>{left}/{CONFIG['DICE_DAILY_LIMIT']}</code>",
        )
    except Exception as exc:
        await rt().db.refund_dice(tid, amount)
        rt().log.exception("Dice error: %s", exc)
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
            await safe_answer(query, "Spin already in progress!", show_alert=True)
        return
    await rt().db.get_user(tg_user)
    ok, locked = await rt().db.try_start_jackpot(tid)
    if not ok:
        msg = f"Daily jackpot limit reached! Resets in {get_time_until_midnight_ist()}."
        if query:
            await safe_answer(query, msg, show_alert=True)
        await safe_reply(update, context, f"🚫 {msg}")
        return
    if query:
        await safe_answer(query, "Spinning reels…")
    rt().sessions.active_locks.add(lock_key)
    n = len(JACKPOT_REELS)
    icon = lambda i: JACKPOT_REELS[i % n]
    spin_no = locked["daily_jackpot_used"]

    def frame(reels: list[int], locks: list[bool], note: str, pct: int) -> str:
        mid = [f"【{icon(i)}】" if locks[p] else f" {icon(i)} " for p, i in enumerate(reels)]
        return (
            f"{header('🎰', 'Prism Jackpot')}\n{TOP_BAR}\n"
            f"<i>{esc(trim_name(locked['name'], 16))} · Spin #{spin_no}/{CONFIG['JACKPOT_DAILY_LIMIT']}</i>\n"
            f"▸ {mid[0]} ┃ {mid[1]} ┃ {mid[2]} ◂\n{MID_BAR}\n"
            f"<i>{note}</i>\n{build_progress_bar(pct, 100, 10)}"
        )

    sent: Message | None = None
    try:
        r1, r2, r3 = random.randrange(n), random.randrange(n), random.randrange(n)
        sent = await safe_reply(update, context, frame([random.randrange(n) for _ in range(3)], [False, False, False], "Spinning reels…", 20))

        async def edit(t: str) -> None:
            if sent:
                try:
                    await with_retry(lambda: context.bot.edit_message_text(chat_id=sent.chat_id, message_id=sent.message_id, text=t, parse_mode=ParseMode.HTML), retries=1)
                except Exception:
                    pass

        await asyncio.sleep(0.7)
        await edit(frame([r1, random.randrange(n), random.randrange(n)], [True, False, False], f"Reel 1 locked · {icon(r1)}", 55))
        await asyncio.sleep(0.8)
        await edit(frame([r1, r2, random.randrange(n)], [True, True, False], "Final reel slowing…" if r1 == r2 else "Reel 2 locked", 85))
        await asyncio.sleep(0.8)

        if r1 == r2 == r3:
            reward, title, lbl = CONFIG["JACKPOT_WIN_3"], "Mega Jackpot!", "Mega Jackpot 3/3"
        elif r1 == r2 or r2 == r3 or r1 == r3:
            reward, title, lbl = CONFIG["JACKPOT_WIN_2"], "Double Match!", "Double Match 2/3"
        else:
            reward, title, lbl = 0, "No Match", "No match"
        final = await rt().db.settle_jackpot(tid, reward, lbl)
        left = max(0, CONFIG["JACKPOT_DAILY_LIMIT"] - final["daily_jackpot_used"])
        res_txt = (
            f"{header('🎰', title)}\n{TOP_BAR}\n"
            f"▸ 【{icon(r1)}】 ┃ 【{icon(r2)}】 ┃ 【{icon(r3)}】 ◂\n{MID_BAR}\n"
            f"Prize · <code>+${fmt(reward)}</code>  ·  Balance · <code>${fmt(final['balance'])}</code>\n"
            f"Spins left · <code>{left}/{CONFIG['JACKPOT_DAILY_LIMIT']}</code>"
        )
        rows = [[btn(f"🎰 Spin Again ({left})", f"jp_again_{tid}")]] if left > 0 else []
        rows.append([btn("💰 Wallet", "act_bal"), btn("‹ Menu", "act_home")])
        if sent:
            try:
                await context.bot.edit_message_text(chat_id=sent.chat_id, message_id=sent.message_id, text=res_txt, parse_mode=ParseMode.HTML, reply_markup=kb(rows))
                return
            except Exception:
                pass
        await safe_reply(update, context, res_txt, kb(rows))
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
        await safe_reply(update, context, f"{header('🧠', 'Anime Quiz')}\n{TOP_BAR}\nUsage: <code>/quiz [easy|medium|hard] [amount]</code>\nEasy 2x · Medium 3x · Hard 4x · Min <code>${fmt(CONFIG['QUIZ_MIN_BET'])}</code>")
        return
    mode, amount = args[0].lower(), is_valid_int_amount(args[1])
    if amount is None or amount < CONFIG["QUIZ_MIN_BET"]:
        await safe_reply(update, context, f"✕ Minimum bet is <code>${fmt(CONFIG['QUIZ_MIN_BET'])}</code>.")
        return
    status, _ = await rt().db.try_start_quiz(tid, amount)
    if status == "limit":
        await safe_reply(update, context, f"🚫 Daily quiz limit reached (0/{CONFIG['QUIZ_DAILY_LIMIT']}).")
        return
    if status == "balance":
        await safe_reply(update, context, f"✕ Insufficient balance: <code>${fmt(u['balance'])}</code>")
        return
    item = random.choice(QUIZ_BANK[mode])
    mult = CONFIG["QUIZ_MULTIPLIERS"][mode]
    qz_id = gen_short_id(byte_len=4)
    rt().sessions.active_quizzes[qz_id] = {
        "userId": tid, "mode": mode, "bet": amount, "mult": mult,
        "payout": amount * mult, "correctIndex": item["a"], "correctText": item["o"][item["a"]], "answered": False,
    }
    markup = kb([[btn(f"{('A', 'B', 'C', 'D')[i]}. {opt}", f"qz_ans_{qz_id}_{i}")] for i, opt in enumerate(item["o"])])
    if await safe_reply(
        update, context,
        f"{header('🧠', f'Quiz · {mode.upper()}')}\n{TOP_BAR}\n"
        f"Stake <code>${fmt(amount)}</code> → Payout <code>${fmt(amount * mult)}</code> ({mult}x)\n{MID_BAR}\n"
        f"<b>{esc(item['q'])}</b>",
        markup,
    ) is None:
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
        await safe_reply(update, context, f"{header('💣', 'Mines Arena')}\n{TOP_BAR}\nUsage: <code>/bid [amount] [easy|medium|hard]</code>\nRange: <code>${fmt(CONFIG['BID_MIN_BET'])}–${fmt(CONFIG['BID_MAX_BET'])}</code>")
        return
    if not (CONFIG["BID_MIN_BET"] <= amount <= CONFIG["BID_MAX_BET"]):
        await safe_reply(update, context, f"✕ Bet must be between <code>${fmt(CONFIG['BID_MIN_BET'])}</code> and <code>${fmt(CONFIG['BID_MAX_BET'])}</code>.")
        return
    ok, locked = await rt().db.try_start_bid(tid, amount)
    if not ok:
        await safe_reply(update, context, f"✕ Insufficient balance: <code>${fmt(u['balance'])}</code>")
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
        target, raw_amt = await rt().db.get_user(reply.from_user), (args[0] if args else None)
    elif args and args[0].startswith("@"):
        target, raw_amt = await rt().db.find_user_by_username(args[0]), (args[1] if len(args) > 1 else None)
    if not target:
        await safe_reply(update, context, f"{header('⚔️', 'PvP Duel')}\n{TOP_BAR}\nUsage: <code>/attack @user</code> (or reply) · Min balance: <code>${fmt(CONFIG['ATTACK_MIN_BAL'])}</code>")
        return
    if target["telegram_id"] == p1["telegram_id"]:
        await safe_reply(update, context, "✕ You cannot challenge yourself.")
        return
    req_bal = CONFIG["ATTACK_MIN_BAL"]
    if raw_amt is not None:
        parsed = is_valid_int_amount(raw_amt)
        if parsed is None or parsed < CONFIG["ATTACK_MIN_BAL"]:
            await safe_reply(update, context, f"✕ Minimum duel requirement is <code>${fmt(CONFIG['ATTACK_MIN_BAL'])}</code>.")
            return
        req_bal = parsed
    if rt().sessions.find_active_duel(p1["telegram_id"]) or rt().sessions.find_active_duel(target["telegram_id"]):
        await safe_reply(update, context, "⏳ One of the players is already in an active duel.")
        return
    if p1["balance"] < req_bal or target["balance"] < req_bal:
        await safe_reply(update, context, f"✕ Both players need at least <code>${fmt(req_bal)}</code>.")
        return
    if p1["daily_attack_used"] >= CONFIG["ATTACK_DAILY_LIMIT"]:
        await safe_reply(update, context, f"🚫 Daily duel limit reached (0/{CONFIG['ATTACK_DAILY_LIMIT']}).")
        return
    duel_id = gen_short_id(byte_len=4)
    duel = {
        "id": duel_id, "status": "pending", "created_at": time.monotonic(), "last_action_at": time.monotonic(),
        "chatId": update.effective_chat.id, "msgId": None,
        "p1Id": p1["telegram_id"], "p1Name": p1["name"], "p2Id": target["telegram_id"], "p2Name": target["name"],
        "minBalRequired": req_bal, "p1Stake": 0, "p2Stake": 0,
        "round": 1, "turn": 1, "p1Score": 0, "p2Score": 0, "p1Roll": None, "history": [], "rolling": False,
    }
    rt().sessions.active_attacks[duel_id] = duel
    sent = await safe_reply(
        update, context,
        f"{header('⚔️', 'Duel Challenge')}\n{TOP_BAR}\n"
        f"<b>{esc(trim_name(p1['name'], 14))}</b> vs <b>{esc(trim_name(target['name'], 14))}</b>\n"
        "▸ Best of 5 dice rounds · Winner takes <b>25%</b>\n"
        "▸ Declining costs <b>5%</b> (sent to global vault)",
        kb([[btn("⚔️ Accept Duel", f"atk_acc_{duel_id}"), btn("🏳️ Decline (-5%)", f"atk_dec_{duel_id}")]]),
    )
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
        receiver, raw_amt = await rt().db.get_user(reply.from_user), args[0]
    elif len(args) == 2 and args[0].startswith("@"):
        receiver, raw_amt = await rt().db.find_user_by_username(args[0]), args[1]
    if not receiver:
        await safe_reply(update, context, f"{header('💸', 'Player Transfer')}\n{TOP_BAR}\nUsage: <code>/transfer @user [amount]</code> (or reply) · 5% tax goes to vault.", auto_delete=True)
        return
    if receiver["telegram_id"] == sender["telegram_id"]:
        await safe_reply(update, context, "✕ You cannot transfer coins to yourself.", auto_delete=True)
        return
    amount = is_valid_int_amount(raw_amt)
    if amount is None or amount < CONFIG["TRANSFER_MIN_AMOUNT"]:
        await safe_reply(update, context, f"✕ Minimum transfer is <code>${fmt(CONFIG['TRANSFER_MIN_AMOUNT'])}</code>.", auto_delete=True)
        return
    if rt().sessions.find_pending_transfer(sender["telegram_id"]):
        await safe_reply(update, context, "⏳ You already have a pending transfer confirmation.", auto_delete=True)
        return
    if sender["balance"] < amount:
        await safe_reply(update, context, f"✕ Insufficient balance: <code>${fmt(sender['balance'])}</code>", auto_delete=True)
        return
    tax, fee_lbl = get_transfer_fee(amount)
    txn_id = gen_short_id("TX", byte_len=3)
    txn = {
        "id": txn_id, "status": "pending", "created_at": time.monotonic(), "chatId": update.effective_chat.id, "msgId": None,
        "senderId": sender["telegram_id"], "senderName": sender["name"],
        "receiverId": receiver["telegram_id"], "receiverName": receiver["name"], "amount": amount,
    }
    rt().sessions.active_transfers[txn_id] = txn
    sent = await safe_reply(
        update, context,
        f"{header('💸', 'Confirm Transfer')}\n{TOP_BAR}\n"
        f"From <b>{esc(trim_name(sender['name'], 14))}</b> → To <b>{esc(trim_name(receiver['name'], 14))}</b>\n"
        f"├─ Amount   · <code>${fmt(amount)}</code>\n"
        f"├─ Vault Tax· {fee_lbl}\n"
        f"└─ Net Sent · <code>${fmt(amount - tax)}</code>\n<i>Expires in 2 minutes.</i>",
        kb([[btn("✓ Confirm Send", f"txn_ok_{txn_id}"), btn("✕ Cancel", f"txn_no_{txn_id}")]]),
        auto_delete=True,
    )
    if sent:
        txn["msgId"] = sent.message_id
    else:
        rt().sessions.active_transfers.pop(txn_id, None)


async def cmd_store(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not allow_cmd(update):
        return
    u = await rt().db.get_user(update.effective_user)
    text, markup = build_store_home_view(u)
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
        markup = kb([[InlineKeyboardButton("🛡️ Open Guild DM", url=f"https://t.me/{uname}?start=guild")]]) if uname else None
        await safe_reply(update, context, f"{header('🛡️', 'Guilds (DM)')}\n{TOP_BAR}\n<i>Manage your guild privately inside the bot DM.</i>", markup, auto_delete=True)
        return
    if sub == "create":
        name = re.sub(r"\s+", " ", " ".join(args[1:])).strip()
        if not (2 <= len(name) <= 18):
            await safe_reply(update, context, "✕ Guild name must be 2–18 characters long.", auto_delete=True)
            return
        status, g = await rt().db.create_guild(u["telegram_id"], name)
        if status == "ok" and g:
            text, markup = build_guild_panel_view(g, u["telegram_id"])
            await safe_reply(update, context, text, markup, auto_delete=True)
        else:
            msgs = {"already_in_guild": "You are already inside a guild.", "name_taken": "That guild name is already taken.", "balance": f"Requires ${fmt(CONFIG['GUILD_CREATE_COST'])}."}
            await safe_reply(update, context, f"✕ {msgs.get(status, 'Could not create guild.')}", auto_delete=True)
        return
    if sub == "invite":
        g = await rt().db.get_guild(u["guild_id"])
        if not g:
            await safe_reply(update, context, "✕ You are not in a guild.", auto_delete=True)
            return
        if u["guild_role"] not in ("leader", "vice"):
            await safe_reply(update, context, "✕ Only the Leader or a Vice-Leader can invite members.", auto_delete=True)
            return
        reply = update.effective_message.reply_to_message
        arg = args[1] if len(args) > 1 else ""
        target = await rt().db.get_user(reply.from_user) if (reply and reply.from_user and not reply.from_user.is_bot) else (await rt().db.find_user_by_username(arg) if arg.startswith("@") else (await rt().db.find_user_by_id(arg) if arg.isdigit() else None))
        if not target or target["guild_id"] is not None or target["telegram_id"] == u["telegram_id"]:
            await safe_reply(update, context, "✕ Invalid player or user already belongs to a guild.", auto_delete=True)
            return
        inv_id = gen_short_id(byte_len=4)
        rt().sessions.active_guild_invites[inv_id] = {"id": inv_id, "guildId": g["id"], "targetId": target["telegram_id"], "created_at": time.monotonic()}
        ok_dm = await safe_dm(
            context.bot,
            target["telegram_id"],
            f"{header('✉️', 'Guild Invitation')}\n{TOP_BAR}\n<b>{esc(u['name'])}</b> invited you to join <b>{esc(g['name'])}</b>.",
            kb([[btn("✓ Accept", f"gld_inv_ok_{inv_id}"), btn("✕ Decline", f"gld_inv_no_{inv_id}")]]),
        )
        await safe_reply(update, context, f"✅ Invite sent to <b>{esc(target['name'])}</b>!" if ok_dm else "⚠️ Could not DM that user (they must start the bot first).", auto_delete=True)
        return
    if sub == "leave":
        status, gname = await rt().db.leave_guild(u["telegram_id"])
        await safe_reply(update, context, f"🗑️ <b>{esc(gname)}</b> was disbanded." if status == "disbanded" else (f"🚪 You left <b>{esc(gname)}</b>." if status == "left" else "✕ You are not in a guild."), auto_delete=True)
        return
    if sub == "disband":
        status, gname = await rt().db.disband_guild(u["telegram_id"])
        await safe_reply(update, context, f"🗑️ <b>{esc(gname)}</b> disbanded." if status == "ok" else "✕ Only the Guild Leader can disband the guild.", auto_delete=True)
        return
    g = await rt().db.get_guild(u["guild_id"])
    if not g:
        await safe_reply(update, context, f"{header('🛡️', 'Guild Hall')}\n{TOP_BAR}\nCreate one with <code>/guild create Name</code> (<code>${fmt(CONFIG['GUILD_CREATE_COST'])}</code>).", kb([back_row("act_home")]), auto_delete=True)
        return
    text, markup = build_guild_panel_view(g, u["telegram_id"])
    await safe_reply(update, context, text, markup, auto_delete=True)


async def cmd_trade_coming_soon(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.effective_user and not is_anonymous_group_actor(update.effective_user):
        await rt().db.get_user(update.effective_user)
    await safe_reply(
        update, context,
        f"{header('⏳', 'Card Trading · Coming Soon')}\n{TOP_BAR}\n"
        "Player-to-player card trading is currently in development so the arena launches rock-solid.\n\n"
        "In the meantime, browse <b>/auction</b>, check your <b>/cards</b>, or open crates in <b>/store</b>!",
        kb([[btn("🔨 Auctions", "act_auction"), btn("🃏 My Cards", "act_cards_ALL_0")], back_row("act_home")]),
        auto_delete=True,
    )


async def _resolve_target_user(update: Update, args: list[str]) -> tuple[dict[str, Any] | None, list[str]]:
    reply = update.effective_message.reply_to_message if update.effective_message else None
    if reply and reply.from_user and not reply.from_user.is_bot and str(reply.from_user.id) != ANON_GROUP_ID:
        return await rt().db.get_user(reply.from_user), args
    if args and args[0].startswith("@"):
        return await rt().db.find_user_by_username(args[0]), args[1:]
    if args and args[0].isdigit() and args[0] != ANON_GROUP_ID:
        u = await rt().db.find_user_by_id(args[0])
        if u is None:
            return {"telegram_id": args[0], "name": f"User {args[0]}", "username": None, "_placeholder": True}, args[1:]
        return u, args[1:]
    return None, args


async def cmd_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Owner & staff control panel plus /admin add|remove shortcuts."""
    if not update.effective_user:
        return
    tid = str(update.effective_user.id)
    is_owner = rt().settings.is_owner(tid)
    has_any_staff = is_owner or any([await has_perm(tid, p) for p in ADMIN_PERMS])
    if not has_any_staff:
        await safe_reply(update, context, "✕ This panel is restricted to authorized staff.", auto_delete=True)
        return
    args = context.args or []
    sub = args[0].lower() if args else ""
    if sub == "add" and is_owner:
        target, _ = await _resolve_target_user(update, args[1:])
        if not target:
            await safe_reply(update, context, "Usage: <code>/admin add @user|ID</code> (or reply)", auto_delete=True)
            return
        adm = await rt().db.add_admin(target["telegram_id"], tid)
        text, markup = build_admin_detail_view(adm)
        await safe_reply(update, context, text, markup)
        return
    if sub in ("remove", "del") and is_owner:
        target, _ = await _resolve_target_user(update, args[1:])
        if not target:
            await safe_reply(update, context, "Usage: <code>/admin remove @user|ID</code> (or reply)", auto_delete=True)
            return
        removed = await rt().db.remove_admin(target["telegram_id"])
        await safe_reply(update, context, "✅ Admin removed." if removed else "✕ That user is not in the admin list.", auto_delete=True)
        return
    text, markup = await build_admin_home_view(tid)
    await safe_reply(update, context, text, markup)


async def cmd_gift(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not await has_perm(update.effective_user.id, "gift"):
        return
    target, rest = await _resolve_target_user(update, context.args or [])
    amount = is_valid_int_amount(rest[0]) if rest else None
    if not target or target.get("_placeholder") or amount is None or amount <= 0:
        await safe_reply(update, context, "Usage: <code>/gift @user|ID|reply &lt;amount&gt;</code>", auto_delete=True)
        return
    updated = await rt().db.grant_gift(target["telegram_id"], amount)
    if not updated:
        await safe_reply(update, context, "✕ Player not found.", auto_delete=True)
        return
    await safe_dm(context.bot, updated["telegram_id"], f"{header('🎀', 'Staff Gift Received')}\n{MID_BAR}\nAmount · <code>+${fmt(amount)}</code>\nNew Balance · <code>${fmt(updated['balance'])}</code>")
    await safe_reply(update, context, f"✅ Sent <code>+${fmt(amount)}</code> to <b>{esc(updated['name'])}</b> (Balance: <code>${fmt(updated['balance'])}</code>)", auto_delete=True)


async def cmd_stats(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not await has_perm(update.effective_user.id, "stats"):
        return
    st = await rt().db.get_admin_stats()
    sess = rt().sessions
    await safe_reply(
        update, context,
        f"{header('📊', 'SQLite 3 Diagnostics')}\n{TOP_BAR}\n"
        f"├─ Engine   · <code>SQLite {sqlite3.sqlite_version} (WAL)</code>\n"
        f"├─ DB + WAL · <code>{st['db_bytes'] / 1024:.1f} KB</code>\n"
        f"├─ Players  · <code>{st['users']:,}</code>  ·  Admins · <code>{st['admins']}</code>\n"
        f"├─ Guilds   · <code>{st['guilds']:,}</code>  ·  Ledger · <code>{st['txns']:,}</code>\n"
        f"├─ Cards    · <code>{st['catalog_cards']}</code> catalog · <code>{st['owned_copies']}</code> owned\n"
        f"├─ Auctions · <code>{st['open_auctions']}</code> open\n"
        f"├─ Supply   · <code>${fmt(st['total_balance'])}</code>\n"
        f"└─ Vault    · <code>${fmt(st['vault'])}</code>\n{MID_BAR}\n"
        f"Sessions · Mines <code>{len(sess.active_mines)}</code> · Duels <code>{len(sess.active_attacks)}</code> · Wizards <code>{len(sess.auction_wizards)}</code>",
        kb([back_row("adm_home", "‹ Admin Panel")]),
        auto_delete=True,
    )


async def cmd_backup(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.effective_user or not rt().settings.is_owner(update.effective_user.id):
        return
    with tempfile.NamedTemporaryFile(prefix="aniverse_backup_", suffix=".db", delete=False) as tmp:
        tmp_path = Path(tmp.name)
    try:
        await rt().db.backup_to(tmp_path)
        with tmp_path.open("rb") as fh:
            await context.bot.send_document(
                chat_id=update.effective_user.id, document=fh,
                filename=f"aniverse_arena_{get_today_ist()}.db",
                caption=f"✅ Online SQLite 3 backup ({get_timestamp_ist()})",
            )
        if update.effective_chat.type != ChatType.PRIVATE:
            await safe_reply(update, context, "✅ Hot SQLite 3 backup sent to your DM.", auto_delete=True)
    finally:
        tmp_path.unlink(missing_ok=True)


async def handle_incoming_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Handle wizard uploads, custom bid/admin prompts, and group XP counting."""
    msg, u, chat = update.effective_message, update.effective_user, update.effective_chat
    if not msg or not u or not chat or is_anonymous_group_actor(u):
        return
    tid = str(u.id)

    # 1. Active 4-step Auction Upload Wizard
    wiz = rt().sessions.auction_wizards.get(tid)
    if wiz is not None and chat.type == ChatType.PRIVATE:
        wiz["updated_at"] = time.monotonic()
        step = wiz["step"]
        if step == 1:
            if not msg.photo:
                await safe_reply(update, context, "⚠️ Please send a <b>Photo</b> for Step 1 (or tap Cancel).", kb([[btn("✕ Cancel", "wiz_cancel")]]))
                return
            wiz["photo_file_id"] = msg.photo[-1].file_id
            wiz["step"] = 2
            text, markup = build_wizard_step_view(wiz)
            await safe_reply(update, context, text, markup)
            return
        if step == 2 and msg.text:
            raw = msg.text.strip()
            if "|" in raw:
                nm, anime = [p.strip() for p in raw.split("|", 1)]
            else:
                nm, anime = raw, "Exclusive Drop"
            if not (2 <= len(nm) <= 48):
                await safe_reply(update, context, "⚠️ Card name must be 2–48 characters.", kb([[btn("‹ Back", "wiz_back_1"), btn("✕ Cancel", "wiz_cancel")]]))
                return
            wiz["name"], wiz["anime"] = nm, (anime[:36] or "Exclusive Drop")
            wiz["step"] = 3
            text, markup = build_wizard_step_view(wiz)
            await safe_reply(update, context, text, markup)
            return
        if step == 3 and msg.text:
            cid = normalize_card_id(msg.text)
            if not cid:
                await safe_reply(update, context, "⚠️ Invalid Card ID. Use 1–12 letters/numbers (e.g. <code>A1</code>).", kb([[btn("‹ Back", "wiz_back_2"), btn("✕ Cancel", "wiz_cancel")]]))
                return
            wiz["card_id"] = cid
            wiz["step"] = 4
            text, markup = build_wizard_step_view(wiz)
            await safe_reply(update, context, text, markup)
            return
        if step == 4 and msg.text:
            txt = msg.text.strip()
            cap = txt.capitalize()
            if cap in AUCTION_RARITIES:
                wiz["rarity"] = cap
            else:
                amt = is_valid_int_amount(txt)
                if amt is None or amt < CONFIG["AUCTION_MIN_START_BID"]:
                    await safe_reply(update, context, f"⚠️ Send a starting bid ≥ <code>${fmt(CONFIG['AUCTION_MIN_START_BID'])}</code> or tap a rarity button.", kb([[btn("‹ Back", "wiz_back_3"), btn("✕ Cancel", "wiz_cancel")]]))
                    return
                wiz["starting_bid"] = amt
            text, markup = build_wizard_step_view(wiz)
            await safe_reply(update, context, text, markup)
            return

    # 2. One-shot input prompts (custom bid, add admin, set auction chat, broadcast)
    prompt = rt().sessions.input_prompts.get(tid)
    if prompt is not None and msg.text:
        rt().sessions.input_prompts.pop(tid, None)
        kind = prompt["kind"]
        raw = msg.text.strip()
        if kind == "custom_bid":
            amt = is_valid_int_amount(raw)
            if amt is None:
                await safe_reply(update, context, "✕ Invalid bid amount.", kb([back_row(f"auc_view_{prompt['auction_id']}", "‹ Back to Lot")]))
                return
            ok, note = await _execute_auction_bid_flow(update, context, int(prompt["auction_id"]), amt)
            await safe_reply(update, context, f"{'✅' if ok else '✕'} {esc(note)}", kb([back_row(f"auc_view_{prompt['auction_id']}", "‹ Back to Lot")]))
            return
        if kind == "add_admin" and rt().settings.is_owner(tid):
            target = await rt().db.find_user_by_username(raw) if raw.startswith("@") else (await rt().db.find_user_by_id(raw) if raw.isdigit() else None)
            if target:
                adm = await rt().db.add_admin(target["telegram_id"], tid)
            elif raw.isdigit() and raw != ANON_GROUP_ID:
                adm = await rt().db.add_admin(raw, tid)
            else:
                await safe_reply(update, context, "✕ Send a valid numeric Telegram ID or registered @username.", kb([back_row("adm_admins", "‹ Back to Admins")]))
                return
            text, markup = build_admin_detail_view(adm)
            await safe_reply(update, context, text, markup)
            return
        if kind == "set_auction_chat" and rt().settings.is_owner(tid):
            if not (re.fullmatch(r"-?\d+", raw) or raw.startswith("@")):
                await safe_reply(update, context, "✕ Send a valid chat ID (e.g. <code>-1001234567890</code>) or <code>@channel</code>.", kb([back_row("adm_home", "‹ Admin Panel")]))
                return
            await rt().db.set_auction_chat_id(raw)
            await safe_reply(update, context, f"✅ Auction announcement chat updated to <code>{esc(raw)}</code>.", kb([back_row("adm_home", "‹ Admin Panel")]))
            return
        if kind == "broadcast" and await has_perm(tid, "notify"):
            sent = await notify_opt_in_users(context.bot, f"{header('📨', 'Arena Announcement')}\n{MID_BAR}\n{esc(raw)}", kb([[btn("⌂ Open Arena", "act_home")]]))
            await safe_reply(update, context, f"✅ Broadcast delivered to <b>{sent}</b> opted-in user(s).", kb([back_row("adm_home", "‹ Admin Panel")]))
            return

    # 3. Group message XP & daily quest progress
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP) and msg.text and not msg.text.startswith("/"):
        if rt().sessions.xp_limiter.allow(tid):
            await rt().db.record_msg_xp(u)


# ============================================================================
# 9. UNIFIED CALLBACK QUERY ROUTER
# ============================================================================

async def _resolve_duel_roll(update: Update, context: ContextTypes.DEFAULT_TYPE, duel: dict[str, Any], tid: str) -> None:
    query = update.callback_query
    if duel["status"] != "playing":
        await safe_answer(query, "This duel has already ended.", show_alert=True)
        return
    expected_id = duel["p1Id"] if duel["turn"] == 1 else duel["p2Id"]
    if tid != expected_id:
        expected_name = duel["p1Name"] if duel["turn"] == 1 else duel["p2Name"]
        await safe_answer(query, f"Waiting for {trim_name(expected_name, 14)}'s turn.", show_alert=True)
        return
    if duel.get("rolling"):
        await safe_answer(query, "Dice is already rolling…", show_alert=True)
        return
    duel["rolling"] = True
    duel["last_action_at"] = time.monotonic()
    await safe_answer(query, "Rolling dice…")
    roll_kb = kb([[btn("🎲 Roll Dice", f"atk_roll_{duel['id']}")]])
    try:
        dice_msg = await context.bot.send_dice(chat_id=duel["chatId"])
        val = dice_msg.dice.value if dice_msg.dice else random.randint(1, 6)
        await asyncio.sleep(2.6)
        if duel["status"] != "playing":
            return
        if duel["turn"] == 1:
            duel["p1Roll"], duel["turn"], duel["last_action_at"] = val, 2, time.monotonic()
            await with_retry(lambda: context.bot.edit_message_text(chat_id=duel["chatId"], message_id=duel["msgId"], text=build_attack_board(duel), parse_mode=ParseMode.HTML, reply_markup=roll_kb), retries=1)
            return
        p1_r, p2_r, cur_r = int(duel["p1Roll"] or 1), int(val), int(duel["round"])
        if p1_r > p2_r:
            duel["p1Score"] += 1
            duel["history"].append(f"<code>R{cur_r}</code> · <b>{p1_r}</b> vs {p2_r} → <b>{esc(trim_name(duel['p1Name'], 8))}</b>")
        elif p2_r > p1_r:
            duel["p2Score"] += 1
            duel["history"].append(f"<code>R{cur_r}</code> · {p1_r} vs <b>{p2_r}</b> → <b>{esc(trim_name(duel['p2Name'], 8))}</b>")
        else:
            duel["history"].append(f"<code>R{cur_r}</code> · {p1_r} vs {p2_r} → <i>Tie</i>")
        duel["p1Roll"], duel["last_action_at"] = None, time.monotonic()
        if cur_r >= 5 and duel["p1Score"] != duel["p2Score"]:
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
            end_txt = (
                f"{header('🏆', 'Duel Victory')}\n{TOP_BAR}\n"
                f"<b>{esc(trim_name(duel['p1Name'], 11))}</b> <code>[{duel['p1Score']}]</code> vs <code>[{duel['p2Score']}]</code> <b>{esc(trim_name(duel['p2Name'], 11))}</b>\n{MID_BAR}\n"
                + "\n".join(duel["history"][-8:]) + f"\n{MID_BAR}\n"
                f"👑 Winner · <b>{esc(trim_name(w_name, 14))}</b> (<code>+${fmt(stolen)}</code> · Bal <code>${fmt(w_doc['balance'])}</code>)\n"
                f"💀 Loser  · <b>{esc(trim_name(l_name, 14))}</b> (<code>-${fmt(stolen)}</code> · Bal <code>${fmt(l_doc['balance'])}</code>)"
            )
            await with_retry(lambda: context.bot.edit_message_text(chat_id=duel["chatId"], message_id=duel["msgId"], text=end_txt, parse_mode=ParseMode.HTML, reply_markup=kb([[btn("💰 Wallet", "act_bal"), btn("🏆 Rankings", "act_lb")]])), retries=1)
            return
        duel["round"], duel["turn"] = cur_r + 1, 1
        await with_retry(lambda: context.bot.edit_message_text(chat_id=duel["chatId"], message_id=duel["msgId"], text=build_attack_board(duel), parse_mode=ParseMode.HTML, reply_markup=roll_kb), retries=1)
    except Exception as exc:
        rt().log.exception("Duel roll error: %s", exc)
    finally:
        duel["rolling"] = False


async def _handle_wizard_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str, tid: str) -> bool:
    query = update.callback_query
    if data == "wiz_start":
        if not await has_perm(tid, "auction"):
            await safe_answer(query, "Missing 'auction' permission.", show_alert=True)
            return True
        wiz = {"step": 1, "photo_file_id": None, "name": "", "anime": "Exclusive Drop", "card_id": "", "rarity": "Epic", "starting_bid": 10_000, "duration_key": "6h", "updated_at": time.monotonic()}
        rt().sessions.auction_wizards[tid] = wiz
        text, markup = build_wizard_step_view(wiz)
        await safe_edit(update, context, text, markup, toast="Upload Step 1/4")
        return True

    wiz = rt().sessions.auction_wizards.get(tid)
    if data == "wiz_cancel":
        rt().sessions.auction_wizards.pop(tid, None)
        await safe_edit(update, context, f"{header('✕', 'Upload Cancelled')}\n{TOP_BAR}\n<i>Draft discarded. Nothing was published.</i>", kb([back_row("act_auction", "‹ Auction Hall")]), toast="Cancelled")
        return True
    if not wiz:
        await safe_answer(query, "No active upload session. Start with /auction upload.", show_alert=True)
        return True
    wiz["updated_at"] = time.monotonic()

    m = re.fullmatch(r"wiz_back_([1-4])", data)
    if m:
        wiz["step"] = int(m.group(1))
        text, markup = build_wizard_step_view(wiz)
        await safe_edit(update, context, text, markup, toast=f"Step {wiz['step']}/4")
        return True

    m = re.fullmatch(r"wiz_rar_(Rare|Epic|Legendary|Mythic)", data)
    if m:
        wiz["rarity"] = m.group(1)
        text, markup = build_wizard_step_view(wiz)
        await safe_edit(update, context, text, markup, toast=f"Rarity: {wiz['rarity']}")
        return True

    m = re.fullmatch(r"wiz_dur_(1h|6h|24h|0)", data)
    if m:
        wiz["duration_key"] = m.group(1)
        text, markup = build_wizard_step_view(wiz)
        await safe_edit(update, context, text, markup, toast=f"Duration: {DURATION_PRESETS[m.group(1)][0]}")
        return True

    if data == "wiz_preview":
        wiz["step"] = 5
        text, markup = build_wizard_step_view(wiz)
        if wiz.get("photo_file_id"):
            await safe_answer(query, "Generating preview…")
            try:
                await context.bot.send_photo(chat_id=update.effective_chat.id, photo=wiz["photo_file_id"], caption=text, parse_mode=ParseMode.HTML, reply_markup=markup)
                return True
            except Exception:
                pass
        await safe_edit(update, context, text, markup, toast="Preview ready")
        return True

    if data == "wiz_publish":
        if not await has_perm(tid, "auction"):
            await safe_answer(query, "Missing 'auction' permission.", show_alert=True)
            return True
        if not wiz.get("photo_file_id") or not wiz.get("name") or not wiz.get("card_id"):
            await safe_answer(query, "Upload draft is incomplete.", show_alert=True)
            return True
        dur_sec = DURATION_PRESETS[wiz.get("duration_key", "6h")][1]
        ends_ts = (time.time() + dur_sec) if dur_sec > 0 else 0.0
        auc = await rt().db.create_auction(
            card_id=wiz["card_id"], name=wiz["name"], anime=wiz["anime"],
            rarity=wiz["rarity"], photo_file_id=wiz["photo_file_id"],
            starting_bid=int(wiz["starting_bid"]), ends_at_ts=ends_ts, created_by=tid,
        )
        rt().sessions.auction_wizards.pop(tid, None)
        posted, post_info = await publish_auction_to_channel(context.bot, auc)
        notified = await notify_opt_in_users(
            context.bot,
            f"{header('🔔', 'New Auction Live!')}\n{MID_BAR}\n"
            f"<b>{esc(auc['card_name'])}</b> <code>[{esc(auc['card_id'])}]</code>\n"
            f"├─ Rarity   · {format_card_rarity(auc['card_rarity'])}\n"
            f"└─ Start Bid· <code>${fmt(auc['starting_bid'])}</code>",
            kb([[btn(f"🔨 View Lot #{auc['id']}", f"auc_view_{auc['id']}")]]),
            exclude_id=tid,
        )
        channel_line = f"Posted to <code>{esc(post_info)}</code>" if posted else f"Skipped ({esc(post_info)})"
        await safe_edit(
            update, context,
            f"{header('🚀', 'Auction Published!')}\n{TOP_BAR}\n"
            f"├─ Lot #   · <code>#{auc['id']}</code> · <b>{esc(auc['card_name'])}</b>\n"
            f"├─ Channel · {channel_line}\n"
            f"└─ Alerts  · Sent to <code>{notified}</code> opted-in player(s)",
            kb([[btn(f"View Lot #{auc['id']}", f"auc_view_{auc['id']}")], back_row("act_auction", "‹ Auction Hall")]),
            toast="Published!",
        )
        return True
    return False


async def _handle_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str, tid: str) -> bool:
    query = update.callback_query
    is_owner = rt().settings.is_owner(tid)
    if data == "adm_home":
        if not (is_owner or any([await has_perm(tid, p) for p in ADMIN_PERMS])):
            await safe_answer(query, "Authorized staff only.", show_alert=True)
            return True
        text, markup = await build_admin_home_view(tid)
        await safe_edit(update, context, text, markup)
        return True
    if data == "adm_stats":
        if not await has_perm(tid, "stats"):
            await safe_answer(query, "Missing 'stats' permission.", show_alert=True)
            return True
        st = await rt().db.get_admin_stats()
        await safe_edit(
            update, context,
            f"{header('📊', 'SQLite 3 Diagnostics')}\n{TOP_BAR}\n"
            f"├─ Size     · <code>{st['db_bytes'] / 1024:.1f} KB</code> (WAL)\n"
            f"├─ Players  · <code>{st['users']:,}</code> · Admins · <code>{st['admins']}</code>\n"
            f"├─ Guilds   · <code>{st['guilds']:,}</code> · Ledger · <code>{st['txns']:,}</code>\n"
            f"├─ Cards    · <code>{st['catalog_cards']}</code> catalog · <code>{st['owned_copies']}</code> owned\n"
            f"├─ Auctions · <code>{st['open_auctions']}</code> open\n"
            f"└─ Supply   · <code>${fmt(st['total_balance'])}</code> · Vault <code>${fmt(st['vault'])}</code>",
            kb([back_row("adm_home", "‹ Admin Panel")]),
        )
        return True
    if data == "adm_lots":
        if not await has_perm(tid, "auction"):
            await safe_answer(query, "Missing 'auction' permission.", show_alert=True)
            return True
        lots = await rt().db.get_open_auctions(limit=10)
        rows = [[btn(f"#{l['id']} [{l['card_id']}] ${fmt(l['current_bid'] or l['starting_bid'])}", f"auc_view_{l['id']}")] for l in lots]
        rows.append([btn("➕ Upload New Lot", "wiz_start")])
        rows.append(back_row("adm_home", "‹ Admin Panel"))
        body = "Select a live lot to manage, close, or cancel:" if lots else "<i>No open auctions right now.</i>"
        await safe_edit(update, context, f"{header('🔨', 'Manage Auctions')}\n{TOP_BAR}\n{body}", kb(rows))
        return True
    if data == "adm_broadcast":
        if not await has_perm(tid, "notify"):
            await safe_answer(query, "Missing 'notify' permission.", show_alert=True)
            return True
        rt().sessions.input_prompts[tid] = {"kind": "broadcast", "created_at": time.monotonic()}
        await safe_edit(update, context, f"{header('📨', 'Broadcast Alert')}\n{TOP_BAR}\nSend the announcement message you want to deliver to all opted-in players.", kb([[btn("✕ Cancel", "adm_cancel_prompt")]]))
        return True
    if data == "adm_cancel_prompt":
        rt().sessions.input_prompts.pop(tid, None)
        text, markup = await build_admin_home_view(tid)
        await safe_edit(update, context, text, markup, toast="Cancelled")
        return True

    # Owner-only admin management routes
    if not is_owner:
        await safe_answer(query, "Owner-only action.", show_alert=True)
        return True

    if data == "adm_tognotify":
        nxt = await rt().db.toggle_notify_enabled()
        text, markup = await build_admin_home_view(tid)
        await safe_edit(update, context, text, markup, toast=f"Auto-alerts {'ON' if nxt else 'OFF'}")
        return True
    if data == "adm_setchat":
        rt().sessions.input_prompts[tid] = {"kind": "set_auction_chat", "created_at": time.monotonic()}
        await safe_edit(update, context, f"{header('📢', 'Set Auction Chat')}\n{TOP_BAR}\nSend the target group/channel ID (e.g. <code>-1001234567890</code>) or <code>@username</code>.", kb([[btn("✕ Cancel", "adm_cancel_prompt")]]))
        return True
    if data == "adm_admins":
        text, markup = await build_admin_list_view()
        await safe_edit(update, context, text, markup)
        return True
    if data == "adm_addprompt":
        rt().sessions.input_prompts[tid] = {"kind": "add_admin", "created_at": time.monotonic()}
        await safe_edit(update, context, f"{header('➕', 'Add Bot Admin')}\n{TOP_BAR}\nSend the player's numeric Telegram ID or registered <code>@username</code>.", kb([[btn("✕ Cancel", "adm_cancel_prompt")]]))
        return True
    m = re.fullmatch(r"adm_edit_(\d+)", data)
    if m:
        adm = await rt().db.get_admin_record(m.group(1))
        if not adm:
            await safe_answer(query, "Admin not found.", show_alert=True)
            return True
        text, markup = build_admin_detail_view(adm)
        await safe_edit(update, context, text, markup)
        return True
    m = re.fullmatch(r"adm_perm_(\d+)_(auction|gift|notify|stats)", data)
    if m:
        adm = await rt().db.toggle_admin_perm(m.group(1), m.group(2))
        if not adm:
            await safe_answer(query, "Admin not found.", show_alert=True)
            return True
        text, markup = build_admin_detail_view(adm)
        await safe_edit(update, context, text, markup, toast=f"Toggled {m.group(2)}")
        return True
    m = re.fullmatch(r"adm_del_(\d+)", data)
    if m:
        await rt().db.remove_admin(m.group(1))
        text, markup = await build_admin_list_view()
        await safe_edit(update, context, text, markup, toast="Admin removed")
        return True
    return False


async def _handle_auction_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str, tid: str) -> bool:
    query = update.callback_query
    if data == "act_auction":
        text, markup = await build_auction_hub_view(tid)
        await safe_edit(update, context, text, markup)
        return True

    m = re.fullmatch(r"auc_view_(\d+)", data)
    if m:
        auc = await rt().db.get_auction(int(m.group(1)))
        if not auc:
            await safe_answer(query, "Auction lot not found.", show_alert=True)
            return True
        can_manage = await has_perm(tid, "auction")
        caption = format_auction_caption(auc)
        markup = build_auction_markup(auc, show_back=True, is_manager=can_manage)
        msg = query.message
        if auc.get("card_photo") and isinstance(msg, Message) and not msg.photo:
            await safe_answer(query)
            try:
                await context.bot.send_photo(chat_id=msg.chat_id, photo=auc["card_photo"], caption=caption, parse_mode=ParseMode.HTML, reply_markup=markup)
                return True
            except Exception:
                pass
        await safe_edit(update, context, caption, markup)
        return True

    m = re.fullmatch(r"auc_bid_(\d+)_(\d+)", data)
    if m:
        ok, note = await _execute_auction_bid_flow(update, context, int(m.group(1)), int(m.group(2)))
        await safe_answer(query, note, show_alert=not ok)
        auc = await rt().db.get_auction(int(m.group(1)))
        if auc and ok:
            can_manage = await has_perm(tid, "auction")
            await safe_edit(update, context, format_auction_caption(auc), build_auction_markup(auc, show_back=True, is_manager=can_manage), toast=note)
        return True

    m = re.fullmatch(r"auc_cust_(\d+)", data)
    if m:
        rt().sessions.input_prompts[tid] = {"kind": "custom_bid", "auction_id": int(m.group(1)), "created_at": time.monotonic()}
        await safe_answer(query, "Send your bid amount in chat.")
        await safe_reply(update, context, f"💬 Send your custom bid amount for Lot <code>#{m.group(1)}</code>:", kb([[btn("✕ Cancel", "adm_cancel_prompt")]]))
        return True

    m = re.fullmatch(r"auc_(close|cancel)_(\d+)", data)
    if m:
        if not await has_perm(tid, "auction"):
            await safe_answer(query, "Missing 'auction' permission.", show_alert=True)
            return True
        is_cancel = m.group(1) == "cancel"
        status, auc = await finalize_auction(context.bot, int(m.group(2)), cancel=is_cancel)
        if not auc:
            await safe_answer(query, "Auction not found.", show_alert=True)
            return True
        await safe_edit(update, context, format_auction_caption(auc, closed_reason=status), build_auction_markup(auc, show_back=True), toast=f"Lot {status}")
        return True
    return False


async def _handle_guild_callback(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str, tid: str) -> bool:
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
            await safe_edit(update, context, f"{header('⌛', 'Invite Expired')}\n<i>This guild invite is no longer active.</i>", toast="Expired")
            return True
        if inv["targetId"] != tid:
            await safe_answer(query, "This invite is not for you.", show_alert=True)
            return True
        rt().sessions.active_guild_invites.pop(inv_id, None)
        if action == "no":
            await safe_edit(update, context, f"{header('✕', 'Invite Declined')}\n<i>You declined the guild invite.</i>", toast="Declined")
            return True
        status, g = await rt().db.join_guild(int(inv["guildId"]), tid)
        if status == "ok" and g:
            text, markup = build_guild_panel_view(g, tid)
            await safe_edit(update, context, text, markup, toast="Joined guild!")
        else:
            msgs = {"missing": "Guild no longer exists.", "already_in_guild": "You are already in a guild.", "full": "Guild is full."}
            await safe_edit(update, context, f"✕ {msgs.get(status, 'Join failed.')}", toast="Failed")
        return True

    m = re.fullmatch(r"gld_panel_(\d+)", data)
    if m:
        g = await rt().db.get_guild(int(m.group(1)))
        if not g or not any(mem["telegram_id"] == tid for mem in g["members"]):
            await safe_answer(query, "You are not a member of this guild.", show_alert=True)
            return True
        text, markup = build_guild_panel_view(g, tid)
        await safe_edit(update, context, text, markup)
        return True

    m = re.fullmatch(r"gld_titles_(\d+)", data)
    if m:
        g = await rt().db.get_guild(int(m.group(1)))
        if not g or not any(mem["telegram_id"] == tid for mem in g["members"]):
            await safe_answer(query, "Not a guild member.", show_alert=True)
            return True
        text, markup = build_guild_titles_view(g, tid)
        await safe_edit(update, context, text, markup)
        return True

    m = re.fullmatch(r"gld_(buytitle|settitle)_(\d+)_(GT[1-4])", data)
    if m:
        op, gid, title_id = m.group(1), int(m.group(2)), m.group(3)
        t_obj = find_guild_title(title_id)
        if op == "buytitle":
            status, g = await rt().db.buy_guild_title(tid, gid, t_obj)
            if status in ("ok", "owned") and g:
                text, markup = build_guild_titles_view(g, tid)
                await safe_edit(update, context, text, markup, toast=f"{'Unlocked' if status == 'ok' else 'Owned'} {t_obj['name']}")
            elif status == "balance":
                await safe_answer(query, f"Requires ${fmt(t_obj['price'])}.", show_alert=True)
            else:
                await safe_answer(query, "Only the Guild Leader can buy titles.", show_alert=True)
        else:
            status, g = await rt().db.set_guild_title(tid, gid, title_id)
            if status == "ok" and g:
                text, markup = build_guild_titles_view(g, tid)
                await safe_edit(update, context, text, markup, toast=f"Equipped {t_obj['name']}")
            else:
                await safe_answer(query, "Unlock this title first or ask the Leader.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_roles_(\d+)_(\d+)", data)
    if m:
        g = await rt().db.get_guild(int(m.group(1)))
        if not g or g["leader_id"] != tid:
            await safe_answer(query, "Only the Guild Leader can manage roles.", show_alert=True)
            return True
        text, markup = build_guild_roles_view(g, int(m.group(2)))
        await safe_edit(update, context, text, markup)
        return True

    m = re.fullmatch(r"gld_vice_(\d+)_(\d+)_(\d+)", data)
    if m:
        status, g = await rt().db.toggle_vice(tid, int(m.group(1)), m.group(2))
        if status in ("vice", "member") and g:
            text, markup = build_guild_roles_view(g, int(m.group(3)))
            await safe_edit(update, context, text, markup, toast=f"Role → {status}")
        else:
            await safe_answer(query, "Action not allowed.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_lead_(\d+)_(\d+)", data)
    if m:
        status, g = await rt().db.transfer_leader(tid, int(m.group(1)), m.group(2))
        if status == "ok" and g:
            text, markup = build_guild_panel_view(g, tid)
            await safe_edit(update, context, text, markup, toast="Leadership transferred!")
        else:
            await safe_answer(query, "Transfer failed.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_kick_(\d+)_(\d+)_(\d+)", data)
    if m:
        status, g = await rt().db.kick_member(tid, int(m.group(1)), m.group(2))
        if status == "ok" and g:
            text, markup = build_guild_roles_view(g, int(m.group(3)))
            await safe_edit(update, context, text, markup, toast="Member removed")
        else:
            await safe_answer(query, "Kick failed.", show_alert=True)
        return True

    m = re.fullmatch(r"gld_leave_(\d+)", data)
    if m:
        status, gname = await rt().db.leave_guild(tid)
        await safe_edit(update, context, f"🗑️ <b>{esc(gname)}</b> disbanded." if status == "disbanded" else f"🚪 Left <b>{esc(gname)}</b>.", kb([back_row("act_home")]), toast="Updated")
        return True

    m = re.fullmatch(r"gld_disband_(\d+)", data)
    if m:
        status, gname = await rt().db.disband_guild(tid, int(m.group(1)))
        if status == "ok":
            await safe_edit(update, context, f"🗑️ <b>{esc(gname)}</b> has been disbanded.", kb([back_row("act_home")]), toast="Disbanded")
        else:
            await safe_answer(query, "Only the Guild Leader can disband.", show_alert=True)
        return True
    return False


async def handle_callback_query(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Master inline callback router."""
    query, user = update.callback_query, update.effective_user
    if query is None or user is None or not query.data:
        return
    if is_anonymous_group_actor(user):
        await safe_answer(query, "Buttons are disabled in anonymous admin mode.", show_alert=True)
        return
    data, tid = query.data, str(user.id)
    u = await rt().db.get_user(user)

    if data == "act_home" or re.fullmatch(r"ref_start_(\d+)", data):
        text, markup = await build_home_view(u, context.bot.username)
        await safe_edit(update, context, text, markup)
        return
    if data == "act_rank":
        text, markup = await build_rank_view(tid)
        await safe_edit(update, context, text, markup)
        return
    m = re.fullmatch(r"ref_rank_(\d+)", data)
    if m:
        text, markup = await build_rank_view(m.group(1))
        await safe_edit(update, context, text, markup)
        return
    if data == "act_bal":
        text, markup = await build_wallet_view(tid)
        await safe_edit(update, context, text, markup)
        return
    if data == "act_history":
        text, markup = await build_history_view(tid, u["name"])
        await safe_edit(update, context, text, markup)
        return
    if data == "act_quests":
        text, markup = await build_quests_view(tid)
        await safe_edit(update, context, text, markup)
        return
    m = re.fullmatch(r"qst_claim_(q_[a-z]+)", data)
    if m:
        status, q, _ = await rt().db.claim_quest(tid, m.group(1))
        toast = f"Claimed +${fmt(q['reward_coins'])}!" if (status == "ok" and q) else f"Quest {status}"
        text, markup = await build_quests_view(tid)
        await safe_edit(update, context, text, markup, toast=toast)
        return
    if data == "act_toggle_notify":
        enabled = await rt().db.toggle_user_notify(tid)
        u["notify_opt_in"] = 1 if enabled else 0
        text, markup = await build_home_view(u, context.bot.username)
        await safe_edit(update, context, text, markup, toast=f"Alerts {'ON' if enabled else 'OFF'}")
        return
    if data == "act_checkin":
        ok, text, markup, next_in = await _do_checkin(user)
        await safe_edit(update, context, text, markup, toast="Check-in claimed!" if ok else f"Next in {next_in}")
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
    if data == "act_guide":
        text, markup = build_guide_view(1)
        await safe_edit(update, context, text, markup)
        return
    m = re.fullmatch(r"gd_p_([1234])", data)
    if m:
        text, markup = build_guide_view(int(m.group(1)))
        await safe_edit(update, context, text, markup)
        return

    # Cards collection & Card Info
    m = re.fullmatch(r"act_cards_(ALL|Common|Rare|Epic|Legendary|Mythic)_(\d+)", data)
    if m:
        text, markup = await build_cards_view(tid, u["name"], rarity=m.group(1), page=int(m.group(2)), back_to="act_home", cb_prefix="act_cards")
        await safe_edit(update, context, text, markup)
        return
    m = re.fullmatch(r"rcards_(\d+)_(ALL|Common|Rare|Epic|Legendary|Mythic)_(\d+)", data)
    if m:
        target_id = m.group(1)
        t_doc = await rt().db.find_user_by_id(target_id) or u
        text, markup = await build_cards_view(target_id, t_doc["name"], rarity=m.group(2), page=int(m.group(3)), back_to=f"ref_rank_{target_id}", cb_prefix=f"rcards_{target_id}")
        await safe_edit(update, context, text, markup)
        return
    m = re.fullmatch(r"cinfo_([A-Za-z0-9_-]+)", data)
    if m:
        await safe_answer(query)
        await send_card_info_msg(update, context, m.group(1))
        return

    # Expanded Store (7 categories + equip + crates)
    if data in ("act_store", "st_home"):
        text, markup = build_store_home_view(u)
        await safe_edit(update, context, text, markup)
        return
    m = re.fullmatch(r"st_cat_(titles|frames|auras|artifacts|passes|boosters|crates)", data)
    if m:
        text, markup = build_store_cat_view(m.group(1), u)
        await safe_edit(update, context, text, markup)
        return
    m = re.fullmatch(r"st_itm_(titles|frames|auras|artifacts|passes|boosters|crates)_([A-Z]\d+)", data)
    if m:
        text, markup = build_store_item_view(m.group(1), m.group(2), u)
        await safe_edit(update, context, text, markup)
        return
    m = re.fullmatch(r"st_eq_(titles|frames|auras)_([A-Z]\d+)", data)
    if m:
        updated = await rt().db.equip_cosmetic(tid, m.group(1), m.group(2))
        if updated:
            text, markup = build_store_item_view(m.group(1), m.group(2), updated)
            await safe_edit(update, context, text, markup, toast="Equipped!")
        else:
            await safe_answer(query, "You do not own this item yet.", show_alert=True)
        return
    m = re.fullmatch(r"st_buy_(titles|frames|auras|artifacts|passes|boosters|crates)_([A-Z]\d+)", data)
    if m:
        cat_key, item_id = m.group(1), m.group(2)
        item = find_store_item(cat_key, item_id)
        if not item:
            await safe_answer(query, "Item not found.", show_alert=True)
            return
        status, updated = await rt().db.buy_store_item(tid, cat_key, item)
        if status == "ok" and updated:
            text, markup = build_store_item_view(cat_key, item_id, updated)
            await safe_edit(update, context, text, markup, toast=f"Purchased {item['name']}!")
        elif status == "owned" and updated:
            text, markup = build_store_item_view(cat_key, item_id, updated)
            await safe_edit(update, context, text, markup, toast="Already owned")
        elif status == "balance":
            await safe_answer(query, f"Low balance! Requires ${fmt(item['price'])}.", show_alert=True)
        else:
            await safe_answer(query, "Purchase failed.", show_alert=True)
        return
    m = re.fullmatch(r"st_open_(K0[1-3])", data)
    if m:
        status, reward, updated = await rt().db.open_crate(tid, m.group(1))
        if status != "ok" or not updated:
            await safe_answer(query, "You have no unopened crates of this type.", show_alert=True)
            return
        qty_left = updated.get("inventory", {}).get(m.group(1), 0)
        rows = [[btn(f"🎲 Open Another ({qty_left})", f"st_open_{m.group(1)}")]] if qty_left > 0 else []
        rows.append([btn("🃏 My Cards", "act_cards_ALL_0"), btn("‹ Crates", "st_cat_crates")])
        await safe_edit(
            update, context,
            f"{header('🎁', 'Crate Opened!')}\n{TOP_BAR}\n"
            f"Reward · <b>{esc(reward['label'])}</b>\n"
            f"Balance · <code>${fmt(updated['balance'])}</code>",
            kb(rows), toast="Crate opened!",
        )
        return

    # Wizard, Admin & Auctions
    if data.startswith("wiz_") and await _handle_wizard_callback(update, context, data, tid):
        return
    if data.startswith("adm_") and await _handle_admin_callback(update, context, data, tid):
        return
    if (data == "act_auction" or data.startswith("auc_")) and await _handle_auction_callback(update, context, data, tid):
        return

    # Games: Jackpot, Quiz, Mines, PvP Duels
    m = re.fullmatch(r"jp_again_(\d+)", data)
    if m:
        if m.group(1) != tid:
            await safe_answer(query, "Use /jackpot to spin your own reels.", show_alert=True)
            return
        await run_jackpot_spin(update, context)
        return
    m = re.fullmatch(r"qz_ans_([A-Za-z0-9]+)_(\d)", data)
    if m:
        qz_id, chosen = m.group(1), int(m.group(2))
        qz = rt().sessions.active_quizzes.get(qz_id)
        if not qz or qz["answered"]:
            await safe_answer(query, "This quiz has already ended.", show_alert=True)
            return
        if qz["userId"] != tid:
            await safe_answer(query, "That is not your quiz.", show_alert=True)
            return
        qz["answered"] = True
        rt().sessions.active_quizzes.pop(qz_id, None)
        is_right = chosen == qz["correctIndex"]
        final, charm = await rt().db.settle_quiz(tid, qz["bet"], qz["payout"], is_right, qz["mode"])
        charm_txt = f"\n🍀 Fortune Charm: <code>+${fmt(charm)}</code>" if charm else ""
        text = (
            f"{header('✅', 'Correct Answer!')}\n{TOP_BAR}\nAnswer · <b>{esc(qz['correctText'])}</b>\nPayout · <code>+${fmt(qz['payout'])}</code> ({qz['mult']}x){charm_txt}\nBalance · <code>${fmt(final['balance'])}</code>"
            if is_right else
            f"{header('✕', 'Wrong Answer')}\n{TOP_BAR}\nCorrect · <b>{esc(qz['correctText'])}</b>\nLost · <code>-${fmt(qz['bet'])}</code> (to vault)\nBalance · <code>${fmt(final['balance'])}</code>"
        )
        await safe_edit(update, context, text, kb([[btn("💰 Wallet", "act_bal"), btn("📜 Quests", "act_quests")]]), toast="Correct!" if is_right else "Wrong!")
        return

    m = re.fullmatch(r"bid_c_([A-Za-z0-9]+)_(\d)", data)
    if m:
        game_id, cell = m.group(1), int(m.group(2))
        game = rt().sessions.active_mines.get(game_id)
        if not game or not game["active"]:
            await safe_answer(query, "Game already finished.", show_alert=True)
            return
        if game["userId"] != tid:
            await safe_answer(query, "Not your Mines board.", show_alert=True)
            return
        if game.get("busy") or cell in game["opened"]:
            await safe_answer(query)
            return
        game["busy"] = True
        try:
            if cell in game["bombs"]:
                game["active"] = False
                rt().sessions.active_mines.pop(game_id, None)
                final, _ = await rt().db.settle_bid(tid, game["bet"], 0, False, calc_bid_multiplier(game), game["modeKey"])
                board_txt, markup = build_mine_board(game, reveal=True)
                await safe_edit(update, context, f"{board_txt}\n{MID_BAR}\n💥 <b>BOOM!</b> Lost <code>-${fmt(game['bet'])}</code> · Bal <code>${fmt(final['balance'])}</code>", markup, toast="Hit a bomb!")
                return
            game["opened"].append(cell)
            if len(game["opened"]) >= game["safeTotal"]:
                game["active"] = False
                rt().sessions.active_mines.pop(game_id, None)
                mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
                final, charm = await rt().db.settle_bid(tid, game["bet"], payout, True, mult, game["modeKey"])
                board_txt, markup = build_mine_board(game, reveal=True)
                extra = f" (+${fmt(charm)} charm)" if charm else ""
                await safe_edit(update, context, f"{board_txt}\n{MID_BAR}\n🏆 <b>CLEARED!</b> Won <code>+${fmt(payout)}</code>{extra} · Bal <code>${fmt(final['balance'])}</code>", markup, toast="Board cleared!")
                return
            board_txt, markup = build_mine_board(game, reveal=False)
            await safe_edit(update, context, board_txt, markup, toast=f"Safe! {calc_bid_multiplier(game):.1f}×")
        finally:
            game["busy"] = False
        return

    m = re.fullmatch(r"bid_out_([A-Za-z0-9]+)", data)
    if m:
        game_id = m.group(1)
        game = rt().sessions.active_mines.get(game_id)
        if not game or not game["active"] or game["userId"] != tid:
            await safe_answer(query, "No active game to cash out.", show_alert=True)
            return
        if not game["opened"]:
            await safe_answer(query, "Reveal at least 1 safe gem before cashing out.", show_alert=True)
            return
        game["active"] = False
        rt().sessions.active_mines.pop(game_id, None)
        mult, payout = calc_bid_multiplier(game), calc_bid_payout(game)
        final, charm = await rt().db.settle_bid(tid, game["bet"], payout, True, mult, game["modeKey"])
        board_txt, markup = build_mine_board(game, reveal=True)
        extra = f" (+${fmt(charm)} charm)" if charm else ""
        await safe_edit(update, context, f"{board_txt}\n{MID_BAR}\n💸 <b>CASHED OUT!</b> <code>+${fmt(payout)}</code> ({mult:.1f}x){extra} · Bal <code>${fmt(final['balance'])}</code>", markup, toast=f"Cashed out ${fmt(payout)}!")
        return

    m = re.fullmatch(r"atk_dec_([A-Za-z0-9]+)", data)
    if m:
        duel = rt().sessions.active_attacks.get(m.group(1))
        if not duel or duel["status"] != "pending" or tid != duel["p2Id"]:
            await safe_answer(query, "Only the challenged player can decline.", show_alert=True)
            return
        duel["status"] = "declined"
        rt().sessions.active_attacks.pop(duel["id"], None)
        penalty, new_bal = await rt().db.apply_attack_reject_penalty(duel["p2Id"])
        await safe_edit(update, context, f"{header('🏳️', 'Duel Declined')}\n{TOP_BAR}\n<b>{esc(trim_name(duel['p2Name'], 14))}</b> declined.\nPenalty · <code>-${fmt(penalty)}</code> (5% to vault) · Bal <code>${fmt(new_bal)}</code>", toast="Declined (-5%)")
        return

    m = re.fullmatch(r"atk_acc_([A-Za-z0-9]+)", data)
    if m:
        duel = rt().sessions.active_attacks.get(m.group(1))
        if not duel or duel["status"] != "pending" or tid != duel["p2Id"]:
            await safe_answer(query, "Only the challenged player can accept.", show_alert=True)
            return
        duel["status"] = "locking"
        status, info = await rt().db.lock_attack_duel(duel["p1Id"], duel["p2Id"], duel["minBalRequired"])
        if status != "ok":
            rt().sessions.active_attacks.pop(duel["id"], None)
            await safe_edit(update, context, f"✕ Duel cancelled ({status}).", toast="Cancelled")
            return
        duel["status"], duel["p1Stake"], duel["p2Stake"], duel["last_action_at"] = "playing", info["p1_stake"], info["p2_stake"], time.monotonic()
        await safe_edit(update, context, build_attack_board(duel), kb([[btn("🎲 Roll Dice", f"atk_roll_{duel['id']}")]]), toast="Duel started!")
        return

    m = re.fullmatch(r"atk_roll_([A-Za-z0-9]+)", data)
    if m:
        duel = rt().sessions.active_attacks.get(m.group(1))
        if not duel:
            await safe_answer(query, "Duel already finished.", show_alert=True)
            return
        await _resolve_duel_roll(update, context, duel, tid)
        return

    # Transfers
    m = re.fullmatch(r"txn_no_(TX[A-Z0-9]+)", data)
    if m:
        txn = rt().sessions.active_transfers.get(m.group(1))
        if not txn or txn["status"] != "pending" or tid != txn["senderId"]:
            await safe_answer(query, "Ticket expired or not yours.", show_alert=True)
            return
        txn["status"] = "cancelled"
        rt().sessions.active_transfers.pop(txn["id"], None)
        await safe_edit(update, context, f"{header('✕', 'Transfer Cancelled')}\n<i>Ticket <code>#{txn['id']}</code> cancelled. No coins charged.</i>", toast="Cancelled")
        return

    m = re.fullmatch(r"txn_ok_(TX[A-Z0-9]+)", data)
    if m:
        txn = rt().sessions.active_transfers.get(m.group(1))
        if not txn or txn["status"] != "pending" or tid != txn["senderId"]:
            await safe_answer(query, "Ticket expired or not yours.", show_alert=True)
            return
        txn["status"] = "processing"
        tax, fee_lbl = get_transfer_fee(txn["amount"])
        status, s_new, r_new = await rt().db.execute_transfer(txn["senderId"], txn["receiverId"], txn["amount"], tax, f"#{txn['id']}")
        rt().sessions.active_transfers.pop(txn["id"], None)
        if status != "ok" or not s_new or not r_new:
            await safe_edit(update, context, "✕ Transfer failed — insufficient balance.", toast="Failed")
            return
        received = txn["amount"] - tax
        await safe_dm(context.bot, r_new["telegram_id"], f"{header('📥', 'Transfer Received')}\n{MID_BAR}\nFrom <b>{esc(s_new['name'])}</b> · <code>+${fmt(received)}</code>\nNew Balance · <code>${fmt(r_new['balance'])}</code>")
        await safe_edit(
            update, context,
            f"{header('✅', 'Transfer Complete')}\n{TOP_BAR}\n"
            f"<code>#{txn['id']}</code> · <b>{esc(trim_name(s_new['name'], 12))}</b> → <b>{esc(trim_name(r_new['name'], 12))}</b>\n"
            f"Sent <code>${fmt(txn['amount'])}</code> · Tax {fee_lbl} · Received <code>+${fmt(received)}</code>\n"
            f"Your Balance · <code>${fmt(s_new['balance'])}</code>",
            kb([[btn("📜 History", "act_history"), btn("💰 Wallet", "act_bal")]]),
            toast="Transfer sent!",
        )
        return

    if data.startswith("gld_") and await _handle_guild_callback(update, context, data, tid):
        return
    await safe_answer(query)


# ============================================================================
# 10. LIFECYCLE, SCHEDULER, APPLICATION BUILDER & ENTRYPOINT
# ============================================================================

async def global_error_handler(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    err = context.error
    if isinstance(err, (NetworkError, TimedOut, RetryAfter)):
        rt().log.warning("Transient Telegram error: %s", err)
        return
    rt().log.exception("Unhandled error for update %r", update, exc_info=err)


async def periodic_maintenance_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """Expire stale duels/transfers/invites and auto-close expired auctions."""
    try:
        await cleanup_expired_duels(context.application)
        await cleanup_expired_transfers(context.application)
        rt().sessions.cleanup_invites()
        for auc_id in await rt().db.get_expired_open_auction_ids():
            await finalize_auction(context.bot, auc_id)
    except Exception as exc:
        rt().log.warning("Periodic maintenance error: %s", exc)


async def post_init(app: Application) -> None:
    await rt().db.init()
    commands = [
        BotCommand("start", "Open Aniverse Arena menu"),
        BotCommand("rank", "Profile card, frame & stats"),
        BotCommand("bal", "Wallet, streak & daily quotas"),
        BotCommand("quests", "Daily quests & bonus rewards"),
        BotCommand("cards", "View your card collection"),
        BotCommand("cardinfo", "Lookup card details by ID"),
        BotCommand("auction", "Live card auction hall"),
        BotCommand("bidcard", "Place a bid on an auction lot"),
        BotCommand("store", "7-category Prism Store"),
        BotCommand("history", "Verified SQLite ledger"),
        BotCommand("checkin", "Daily bonus + streak reward"),
        BotCommand("dice", "Dice multiplier (1x-6x)"),
        BotCommand("jackpot", "Spin 3-reel jackpot"),
        BotCommand("quiz", "Anime trivia game"),
        BotCommand("bid", "3x3 Mines Arena"),
        BotCommand("attack", "PvP 5-round dice duel"),
        BotCommand("transfer", "Send coins with confirmation"),
        BotCommand("guild", "Manage your guild in DM"),
        BotCommand("leaderboard", "Rich, guild & level rankings"),
        BotCommand("notify", "Toggle auction DM alerts"),
        BotCommand("guide", "Interactive 4-page guide"),
        BotCommand("trade", "Card trading (Coming Soon)"),
        BotCommand("admin", "Staff & owner control panel"),
    ]
    try:
        await app.bot.set_my_commands(commands)
    except Exception as exc:
        rt().log.warning("Could not register menu commands: %s", exc)
    if app.job_queue is not None:
        app.job_queue.run_repeating(periodic_maintenance_job, interval=30.0, first=20.0, name="arena_maintenance")
    rt().log.info("Aniverse Arena ready (SQLite %s · %s)", sqlite3.sqlite_version, rt().settings.db_path)


async def post_shutdown(app: Application) -> None:
    await rt().sessions.auto_delete.shutdown()
    await rt().db.close()
    rt().log.info("Aniverse Arena shut down cleanly.")


def build_application(settings: Settings | None = None) -> Application:
    global RT
    cfg = settings or Settings.from_env()
    log = configure_logging(cfg.log_level)
    RT = BotRuntime(
        settings=cfg,
        db=SQLiteDatabase(cfg.db_path, default_auction_chat_id=cfg.auction_chat_id),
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

    # Core & Economy
    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("rank", cmd_rank))
    app.add_handler(CommandHandler(["bal", "wallet"], cmd_bal))
    app.add_handler(CommandHandler("history", cmd_history))
    app.add_handler(CommandHandler("quests", cmd_quests))
    app.add_handler(CommandHandler(["checkin", "daily"], cmd_checkin))
    app.add_handler(CommandHandler(["leaderboard", "lb", "top"], cmd_leaderboard))
    app.add_handler(CommandHandler("guide", cmd_guide))
    app.add_handler(CommandHandler("notify", cmd_notify))

    # Cards & Live Auctions
    app.add_handler(CommandHandler(["cards", "mycards"], cmd_cards))
    app.add_handler(CommandHandler("cardinfo", cmd_cardinfo))
    app.add_handler(CommandHandler("auction", cmd_auction))
    app.add_handler(CommandHandler("bidcard", cmd_bidcard))
    app.add_handler(CommandHandler("trade", cmd_trade_coming_soon))

    # Games, Store, Transfers & Guilds
    app.add_handler(CommandHandler("dice", cmd_dice))
    app.add_handler(CommandHandler("jackpot", cmd_jackpot))
    app.add_handler(CommandHandler("quiz", cmd_quiz))
    app.add_handler(CommandHandler("bid", cmd_bid))
    app.add_handler(CommandHandler("attack", cmd_attack))
    app.add_handler(CommandHandler("transfer", cmd_transfer))
    app.add_handler(CommandHandler(["store", "shop"], cmd_store))
    app.add_handler(CommandHandler("guild", cmd_guild))

    # Admin & Owner Toolkit
    app.add_handler(CommandHandler("admin", cmd_admin))
    app.add_handler(CommandHandler("gift", cmd_gift))
    app.add_handler(CommandHandler("stats", cmd_stats))
    app.add_handler(CommandHandler("backup", cmd_backup))

    # Callbacks, Wizard/Photo/Prompt/XP Listener & Error Handler
    app.add_handler(CallbackQueryHandler(handle_callback_query))
    app.add_handler(MessageHandler((filters.TEXT | filters.PHOTO) & ~filters.COMMAND, handle_incoming_message))
    app.add_error_handler(global_error_handler)
    return app


def main() -> None:
    app = build_application()
    app.run_polling(drop_pending_updates=True, allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
