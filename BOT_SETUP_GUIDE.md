# Aniverse Arena Telegram Bot — SQLite 3 Setup & Run Guide

Zero external database required! Everything runs locally in a single, ACID-safe **SQLite 3** file (`data/aniverse_arena.db`) using WAL mode, foreign keys, `CHECK (balance >= 0)` constraints, and atomic transactions.

## 1. BotFather Setup
1. Message **@BotFather** on Telegram and run `/newbot`.
2. Copy the HTTP API Token (`123456789:ABC...`).
3. Recommended settings:
   - `/setprivacy` → choose your bot → **Disable** (lets `/attack`, `/rank`, and XP message counting see group messages without replies).
   - `/setjoingroups` → **Enable**.
   - All commands are registered automatically on startup.

## 2. Local Setup & Run (Python 3.11+)
```bash
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install --upgrade pip
pip install -r requirements.txt

cp .env.bot.example .env
# Edit .env and add your BOT_TOKEN and numeric OWNER_ID

python3 aniverse_bot.py
```

On first launch the bot automatically creates `data/aniverse_arena.db`, enables WAL mode and foreign keys, initializes all 10 normalized tables and indexes, and starts polling.

## 3. What Was Rebuilt & Upgraded
- **100% SQLite 3 (Zero MongoDB)**: Removed `motor`, `pymongo`, and external cluster setup. Uses Python's stdlib `sqlite3` with `WAL` journaling, `BEGIN IMMEDIATE` atomic transactions, `PRAGMA foreign_keys = ON`, and `CHECK (balance >= 0)` database-level safety.
- **Full Relational Schema (10 tables)**: `users`, `guilds`, `guild_members`, `guild_titles`, `user_cards`, `user_titles`, `user_inventory`, `global_state`, `transactions` (immutable economy ledger), and `trades`.
- **New Features Added**:
  - **`/checkin` Streak Bonus**: Consecutive IST daily claims award `+$100`/day streak bonus (up to `+$1,000` extra = `$2,000/day`).
  - **`/history`**: View your last 8 verified economy ledger transactions (transfers, gifts, store buys, games, duels).
  - **`/bal`** (alias `/wallet`): Compact live wallet snapshot with rank, streak, vault, and today's remaining quotas.
  - **`/stats`** (Owner-only): Real-time SQLite database size, economy supply, player/guild counts, vault balance, and active games.
  - **`/backup`** (Owner-only): Hot online snapshot via `sqlite3.Connection.backup()` sent straight to the owner's DM as a `.db` file.
  - **Command Aliases**: `/daily` → `/checkin`, `/lb` & `/top` → `/leaderboard`, `/shop` → `/store`.
  - **Crash-safe Atomic Economy**: Transfers, duels, store purchases, guild creation/titles/roles, and betting games run inside single indivisible SQLite transactions.
