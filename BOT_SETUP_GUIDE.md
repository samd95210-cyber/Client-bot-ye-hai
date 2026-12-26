# Aniverse Arena Telegram Bot — Python Setup & Run Guide

## 1. BotFather Setup
1. Open Telegram and message **@BotFather**.
2. Send `/newbot`, choose a display name (e.g., `Aniverse Arena`), and a username ending in `bot` (e.g., `aniverse_arena_bot`).
3. Copy the generated **HTTP API Token** (format: `123456789:ABC...`).
4. Optional recommended settings in `@BotFather`:
   - `/setprivacy` → Select your bot → **Disable** (required if you want `/attack`, `/rank`, and XP counting to read all group messages without requiring replies).
   - `/setjoingroups` → **Enable**.
   - `/setdescription` and `/setuserpic` to brand your bot.
   - Commands are registered automatically on startup by `aniverse_bot.py`.

## 2. Database Setup (MongoDB)
1. Create a free cluster on [MongoDB Atlas](https://www.mongodb.com/atlas) (or run MongoDB locally).
2. Create a database user and whitelist your server IP (or `0.0.0.0/0` for cloud hosts).
3. Copy the `mongodb+srv://...` connection string.

## 3. Local Setup & Run (Python 3.11+)
```bash
# Verify Python 3.11+
python3 --version

# Create and activate a virtual environment
python3 -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate

# Install dependencies
pip install --upgrade pip
pip install -r requirements.txt

# Configure environment variables
cp .env.bot.example .env
# Edit .env and fill in BOT_TOKEN, MONGO_URI, and OWNER_ID

# Run the bot
python3 aniverse_bot.py
```

## 4. What Was Upgraded from Node.js (`index.js` + `data.js`)
- **Modern Async Python 3.11+**: Migrated from Telegraf/Mongoose to `python-telegram-bot` v21+ and `motor` (non-blocking async MongoDB).
- **Single-File Modular Architecture**: Cleanly separated layers inside `aniverse_bot.py` (`Settings`, `Catalog`, `Formatters`, `Database`, `SessionStore`, `Views`, `Handlers`, `Callbacks`, `App Bootstrap`).
- **Security & Correctness Fixes**:
  - Fixed the no-op HTML escaper bug from the original JS (`&`, `<`, `>` are now properly escaped with `html.escape`).
  - Replaced non-atomic `attack` daily-limit rollover with date-guarded atomic MongoDB updates.
  - Added atomic `$addToSet` guards + automatic refunds on guild title purchase and Mines/Quiz/Transfer error paths.
  - Enforced per-user sliding-window command rate limiting to protect against spam bursts.
- **Resilience & Observability**:
  - Structured logging with timestamped levels and `httpx` noise suppression.
  - Global error handler plus `RetryAfter`, `TimedOut`, and `BadRequest("Message is not modified")` resilience.
  - Background expiry sweep for duels (5m pending / 10m idle refund), transfers (2m), and guild invites (5m).
  - Tracked auto-delete tasks with graceful cancellation and DB cleanup on `SIGINT`/`SIGTERM`.
