# Aniverse Arena — Advanced Anime & Economy Telegram Bot

A high-performance, asynchronous Python Telegram RPG, economy, and mini-game bot built for **Python 3.11+** using **`python-telegram-bot` v21+** and robust, ACID-safe local **SQLite 3** (with WAL mode, foreign keys, and atomic transactions).

---

## 🚀 Key Features

- **Zero External Database**: Fully self-contained local SQLite 3 database (`data/aniverse_arena.db`) with Write-Ahead Logging (WAL) and strict constraints.
- **Factions & Progression**: Choose between **Pirate** (☠), **Hunter** (⟡), and **Marine** (⛨) factions, climb bounties, level up, and unlock titles.
- **Button-Driven Navigation**: Interactive inline keyboard menus with universal `‹ Back` and `✕ Cancel` navigation.
- **Expanded Store & Collection**: 6 store sections (Titles, Avatar Frames, Auras, Artifacts, Passes, and Crates) with stackable card inventory (`/cards`, `/mycards`, `/cardinfo <ID>`).
- **Advanced Auctions & Broadcasts**: 4-step Auction Upload Wizard with preview, automatic posting to configured auction chat (`AUCTION_CHAT_ID`), broadcast alerts to active groups, outbid escrow refunds, and admin deletion controls.
- **Mini-Games & Raids**: Mines, Dice, Slots, Roulette, Quiz, WordGrid, Poneglyph Decryption, PvP Attacks, and World Boss Raids.
- **Guilds & Economy**: Create/join guilds, treasury management, daily check-in streaks (`/checkin`), secure peer transfers (`/pay`), and an immutable transaction ledger (`/history`).
- **Owner & Admin Panel**: Real-time database stats (`/stats`), hot online database backup sent to DM (`/backup`), and granular admin permissions.

---

## 🛠️ Step 1: BotFather Setup

1. Open Telegram and message **@BotFather** (`https://t.me/BotFather`).
2. Send `/newbot` and follow the prompts to name your bot and choose a username (e.g., `AniverseArenaBot`).
3. Copy your HTTP API Token (`123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ`).
4. Recommended BotFather settings:
   - `/setprivacy` → Select your bot → **Disable** (allows the bot to read group messages for XP counting and game triggers).
   - `/setjoingroups` → **Enable** (allows adding the bot to group chats and channels).
   - `/setcommands` → Set the bot command list (automatically registered on startup).

---

## 📦 Step 2: Local Installation & Setup (Python 3.11+)

Ensure you have **Python 3.11+** and `pip` installed on your system.

```bash
# 1. Clone or open the project directory
cd /app/applet  # (or your project root)

# 2. Create and activate a Python virtual environment
python3 -m venv .venv
source .venv/bin/activate        # On Windows: .venv\Scripts\activate

# 3. Upgrade pip and install required dependencies
pip install --upgrade pip
pip install -r requirements.txt
```

---

## ⚙️ Step 3: Environment Configuration (`.env`)

1. Copy the example environment file:
   ```bash
   cp .env.example .env
   ```
2. Open `.env` and configure your settings:
   ```env
   # Telegram Bot Token from @BotFather
   BOT_TOKEN=123456789:ABCdefGhIJKlmNoPQRsTUVwxyZ

   # Your Telegram User ID (numeric, e.g., 987654321) for Owner / Admin privileges
   OWNER_ID=987654321

   # Optional: Telegram Chat ID for automated live auction broadcasts & new card notifications
   AUCTION_CHAT_ID=-1001234567890

   # Database path (stored locally in SQLite WAL mode)
   DB_PATH=data/aniverse_arena.db

   # Logging level
   LOG_LEVEL=INFO
   ```

---

## ▶️ Step 4: Running the Bot

Start your Telegram bot by running:

```bash
python3 aniverse_bot.py
```

On first launch, the bot will automatically:
- Create the `data/` directory and initialize `data/aniverse_arena.db`.
- Enable SQLite **WAL mode**, foreign keys, and strict CHECK constraints.
- Create all normalized tables (`users`, `guilds`, `user_cards`, `transactions`, `auctions`, etc.) and indexes.
- Register bot commands and start polling Telegram for updates.

---

## 📋 Core Bot Commands Reference

| Command | Description |
| :--- | :--- |
| `/start` | Open the main interactive dashboard and menu. |
| `/profile` | View your faction, level, bounty, titles, and stats. |
| `/wallet` (or `/bal`) | Check your Berries/Beli balance, vault, and daily quotas. |
| `/checkin` (or `/daily`) | Claim your daily check-in streak bonus. |
| `/leaderboard` (or `/top`) | View 4-page leaderboards (Rich, Guilds, Level, Titles). |
| `/store` (or `/shop`) | Browse the 6 store categories and purchase items/cards. |
| `/cards` | Open card collection viewer and card info. |
| `/guild` | Create, manage, or join guilds and crew treasuries. |
| `/auction` | Browse live auctions or launch the 4-step auction wizard. |
| `/games` | Play interactive mini-games (Mines, Slots, Quiz, Dice, etc.). |
| `/history` | View your recent immutable economy ledger transactions. |
| `/help` | Display the interactive game guide and command list. |
| `/stats` | *(Owner Only)* View real-time database stats and economy supply. |
| `/backup` | *(Owner Only)* Receive a hot online database `.db` backup file in DM. |

---

## 🛡️ Database & ACID Reliability

The bot uses Python's built-in `sqlite3` module with industrial-grade safety measures:
- **WAL Journaling**: Allows concurrent reads while writing.
- **Atomic Transactions**: Transfers, duels, store purchases, and auctions use `BEGIN IMMEDIATE` transactions to prevent double-spending or race conditions.
- **Data Integrity**: Enforces foreign key constraints and `CHECK (balance >= 0)` database-level invariants.
