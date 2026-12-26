require('dotenv').config();
const mongoose = require('mongoose');
const { Telegraf, Markup } = require('telegraf');
const { ANIME_CARDS, JACKPOT_ICONS, QUIZ_BANK } = require('./data');

if (!process.env.BOT_TOKEN) {
  console.error('❌ .env me BOT_TOKEN missing hai!');
  process.exit(1);
}
if (!process.env.MONGO_URI) {
  console.error('❌ .env me MONGO_URI missing hai!');
  process.exit(1);
}

const bot = new Telegraf(process.env.BOT_TOKEN);
const OWNER_IDS = new Set(
  String(process.env.OWNER_ID || '')
    .split(',')
    .map((s) => s.trim())
    .filter(Boolean)
);
const isOwner = (id) => OWNER_IDS.has(String(id));

const TOP_DIV = '══════════▫▣▫══════════';
const MID_DIV = '──────────▫▣▫──────────';
const ANON_GROUP_ID = '1087968824';
const EXCLUDED_USER_FILTER = {
  telegramId: { $ne: ANON_GROUP_ID },
  username: { $ne: 'groupanonymousbot' },
};

// --- Game & XP Config ---
const CONFIG = {
  START_BALANCE: 0,
  CHECKIN_REWARD: 1000,
  DICE_DAILY_LIMIT: 20,
  DICE_MIN_BET: 1000,
  JACKPOT_DAILY_LIMIT: 10,
  JACKPOT_WIN_3: 50000,
  JACKPOT_WIN_2: 20000,
  QUIZ_DAILY_LIMIT: 10,
  QUIZ_MIN_BET: 1000,
  QUIZ_MULTIPLIERS: { easy: 2, medium: 3, hard: 4 },
  ATTACK_DAILY_LIMIT: 10,
  ATTACK_MIN_BAL: 100000,
  ATTACK_REJECT_PENALTY: 0.05,
  ATTACK_STEAL_PERCENT: 0.25,
  ATTACK_PENDING_EXPIRE_MS: 5 * 60 * 1000,
  ATTACK_PLAY_TIMEOUT_MS: 10 * 60 * 1000,
  TRANSFER_MIN_AMOUNT: 1,
  TRANSFER_TAX_PERCENT: 0.05,
  TRANSFER_CONFIRM_EXPIRE_MS: 2 * 60 * 1000,
  BID_MIN_BET: 1000,
  BID_MAX_BET: 100000,
  BID_MODES: {
    easy:   { label: 'EASY',   icon: '🟢', bombs: 1, stepMult: 0.3 },
    medium: { label: 'MEDIUM', icon: '🟡', bombs: 2, stepMult: 0.6 },
    hard:   { label: 'HARD',   icon: '🔴', bombs: 3, stepMult: 1.0 },
  },
  GUILD_CREATE_COST: 100000,
  GUILD_MAX_MEMBERS: 10,
  GUILD_INVITE_EXPIRE_MS: 5 * 60 * 1000,
  XP: {
    MSG: 10,
    CHECKIN: 50,
    GAME_PLAY: 20,
    GAME_WIN: 40,
    AUCTION_WIN: 100,
  },
  MSG_COOLDOWN_MS: 5000,
  AUCTION_DURATION_MINS: 60,
  AUTO_DELETE_MS: 30000,
};

const GUILD_TITLES = [
  { id: 'GT1', name: 'Initiate',  emoji: '🛡️', price: 0 },
  { id: 'GT2', name: 'Vanguard',  emoji: '⚔️', price: 500000 },
  { id: 'GT3', name: 'Sovereign', emoji: '👑', price: 2000000 },
  { id: 'GT4', name: 'Mythic',    emoji: '🌌', price: 10000000 },
];

// ==========================================
// AUTO-DELETE ON LAST CLICK (30 SECONDS — NON-GAME CARDS)
// ==========================================
const autoDeleteTimers = new Map();

function clearAutoDelete(chatId, messageId) {
  if (!chatId || !messageId) return;
  const key = `${chatId}:${messageId}`;
  const existing = autoDeleteTimers.get(key);
  if (existing) {
    clearTimeout(existing);
    autoDeleteTimers.delete(key);
  }
}

function scheduleAutoDelete(chatId, messageId, delayMs = CONFIG.AUTO_DELETE_MS) {
  if (!chatId || !messageId) return;
  const key = `${chatId}:${messageId}`;
  const existing = autoDeleteTimers.get(key);
  if (existing) clearTimeout(existing);

  const timer = setTimeout(() => {
    autoDeleteTimers.delete(key);
    bot.telegram.deleteMessage(chatId, messageId).catch(() => {});
  }, delayMs);

  if (typeof timer.unref === 'function') timer.unref();
  autoDeleteTimers.set(key, timer);
}

function trackBotMessage(msg, delayMs = CONFIG.AUTO_DELETE_MS) {
  if (msg?.chat?.id && msg?.message_id) {
    scheduleAutoDelete(msg.chat.id, msg.message_id, delayMs);
  }
  return msg;
}

function touchCallbackMessage(ctx, delayMs = CONFIG.AUTO_DELETE_MS) {
  const msg = ctx?.callbackQuery?.message;
  if (msg?.chat?.id && msg?.message_id) {
    scheduleAutoDelete(msg.chat.id, msg.message_id, delayMs);
  }
}

function isAnonymousGroupActor(ctx) {
  const tgUser = ctx?.from;
  if (!tgUser) return true;
  if (String(tgUser.id) === ANON_GROUP_ID) return true;
  if (String(tgUser.username || '').toLowerCase() === 'groupanonymousbot') return true;
  return false;
}

// ==========================================
// STORE CATALOG (10 TITLES + 3 CATEGORIES)
// ==========================================
const STORE_CATEGORIES = {
  titles: {
    key: 'titles',
    title: 'TITLES',
    icon: '👑',
    subtitle: '10 prestige titles · equip in /rank',
  },
  artifacts: {
    key: 'artifacts',
    title: 'ARTIFACTS',
    icon: '⚡',
    subtitle: 'iconic relics & collector items',
  },
  auras: {
    key: 'auras',
    title: 'AURAS',
    icon: '🌀',
    subtitle: 'visual energy & flex effects',
  },
  passes: {
    key: 'passes',
    title: 'PASSES',
    icon: '🎟️',
    subtitle: 'arena perks & booster tokens',
  },
};

const STORE_TITLES = [
  { id: 'T01', name: 'Pirate King',     emoji: '🏴‍☠️', tier: 'Tier 1',  price: 1000000,  desc: 'Ruler of uncharted seas.' },
  { id: 'T02', name: 'Dragon Lord',     emoji: '🐉',   tier: 'Tier 2',  price: 1500000,  desc: 'Commands ancient draconic might.' },
  { id: 'T03', name: 'Demon Slayer',    emoji: '⚔️',   tier: 'Tier 3',  price: 2500000,  desc: 'Blade forged in night hunts.' },
  { id: 'T04', name: 'Soul Reaper',     emoji: '🗡️',   tier: 'Tier 4',  price: 4000000,  desc: 'Guides spirits beyond the veil.' },
  { id: 'T05', name: 'Saiyan God',      emoji: '🔥',   tier: 'Tier 5',  price: 6500000,  desc: 'Crimson divinity awakened.' },
  { id: 'T06', name: 'Hashira',         emoji: '🌬️',   tier: 'Tier 6',  price: 10000000, desc: 'Supreme pillar of the corps.' },
  { id: 'T07', name: 'Hokage',          emoji: '🧥',   tier: 'Tier 7',  price: 16000000, desc: 'Will of fire carried forward.' },
  { id: 'T08', name: 'Celestial God',    emoji: '✨',   tier: 'Tier 8',  price: 25000000, desc: 'Radiant authority over stars.' },
  { id: 'T09', name: 'Shadow Monarch',  emoji: '🌑',   tier: 'Tier 9',  price: 35000000, desc: 'Sovereign of the eternal army.' },
  { id: 'T10', name: 'King of Curses',  emoji: '👑',   tier: 'Tier 10', price: 50000000, desc: 'Apex calamity of the arena.' },
];

const STORE_ITEMS = {
  artifacts: [
    { id: 'A01', name: 'Straw Relic',    emoji: '👒', tier: 'Rare',      price: 250000,  desc: 'Worn emblem of a grand voyage.' },
    { id: 'A02', name: 'Cursed Finger',  emoji: '🩸', tier: 'Epic',      price: 1200000, desc: 'Sealed fragment pulsing with energy.' },
    { id: 'A03', name: 'Spirit Blade',   emoji: '🔮', tier: 'Mythic',    price: 5000000, desc: 'Resonates with pure soul pressure.' },
  ],
  auras: [
    { id: 'U01', name: 'Crimson Spark',  emoji: '🔴', tier: 'Rare',      price: 300000,  desc: 'Sharp red combat trail.' },
    { id: 'U02', name: 'Void Mist',      emoji: '🟣', tier: 'Epic',      price: 1500000, desc: 'Drifting eclipse haze.' },
    { id: 'U03', name: 'Astral Crown',   emoji: '🌌', tier: 'Legendary', price: 8000000, desc: 'Golden starlight halo.' },
  ],
  passes: [
    { id: 'P01', name: 'Arena Voucher',  emoji: '🎫', tier: 'Utility',   price: 100000,  desc: 'Collector pass for arena events.' },
    { id: 'P02', name: 'Vault Seal',     emoji: '🛡️', tier: 'Utility',   price: 750000,  desc: 'Royal crest for vault patrons.' },
  ],
};

function findStoreItem(catKey, itemId) {
  if (catKey === 'titles') {
    return STORE_TITLES.find((t) => t.id === itemId) || null;
  }
  const list = STORE_ITEMS[catKey] || [];
  return list.find((it) => it.id === itemId) || null;
}

// ==========================================
// FONT HELPERS (BOLD SERIF + SMALL CAPS)
// ==========================================
const SMALL_CAPS_MAP = {
  a: 'ᴀ', b: 'ʙ', c: 'ᴄ', d: 'ᴅ', e: 'ᴇ', f: 'ꜰ', g: 'ɢ', h: 'ʜ', i: 'ɪ',
  j: 'ᴊ', k: 'ᴋ', l: 'ʟ', m: 'ᴍ', n: 'ɴ', o: 'ᴏ', p: 'ᴘ', q: 'ǫ', r: 'ʀ',
  s: 'ꜱ', t: 'ᴛ', u: 'ᴜ', v: 'ᴠ', w: 'ᴡ', x: 'x', y: 'ʏ', z: 'ᴢ',
};

const sc = (str = '') =>
  String(str).toLowerCase().replace(/[a-z]/g, (ch) => SMALL_CAPS_MAP[ch] || ch);

const sb = (str = '') =>
  String(str).replace(/[A-Za-z]/g, (ch) => {
    const code = ch.charCodeAt(0);
    if (code >= 65 && code <= 90) return String.fromCodePoint(0x1D400 + (code - 65));
    if (code >= 97 && code <= 122) return String.fromCodePoint(0x1D41A + (code - 97));
    return ch;
  });

// ==========================================
// MONGODB REAL-TIME SCHEMAS
// ==========================================
const guildSchema = new mongoose.Schema(
  {
    name: { type: String, required: true, unique: true, trim: true },
    emoji: { type: String, default: '🛡️' },
    leaderId: { type: String, required: true },
    viceLeaderIds: { type: [String], default: [] },
    ownedTitles: { type: [String], default: ['GT1'] },
    guildTitleId: { type: String, default: 'GT1' },
    level: { type: Number, default: 1 },
  },
  { timestamps: true }
);

const userSchema = new mongoose.Schema(
  {
    telegramId: { type: String, required: true, unique: true, index: true },
    name: { type: String, default: 'Player' },
    username: { type: String, default: '', index: true },
    balance: { type: Number, default: CONFIG.START_BALANCE },
    xp: { type: Number, default: 0 },
    wins: { type: Number, default: 0 },
    losses: { type: Number, default: 0 },
    bidWins: { type: Number, default: 0 },
    bidLosses: { type: Number, default: 0 },
    attackWins: { type: Number, default: 0 },
    attackLosses: { type: Number, default: 0 },
    cards: { type: [String], default: [] },
    ownedTitles: { type: [String], default: [] },
    equippedTitle: { type: String, default: '' },
    inventory: { type: [String], default: [] },
    guildId: { type: mongoose.Schema.Types.ObjectId, ref: 'Guild', default: null, index: true },
    daily: {
      date: { type: String, default: '' },
      checkedIn: { type: Boolean, default: false },
      diceUsed: { type: Number, default: 0 },
      jackpotUsed: { type: Number, default: 0 },
      quizUsed: { type: Number, default: 0 },
      attackUsed: { type: Number, default: 0 },
      msgs: { type: Number, default: 0 },
    },
    weekly: {
      weekKey: { type: String, default: '' },
      msgs: { type: Number, default: 0 },
    },
  },
  { timestamps: true }
);

userSchema.index({ balance: -1, xp: -1 });
userSchema.index({ xp: -1, balance: -1 });
userSchema.index({ 'daily.date': 1, 'daily.msgs': -1 });
userSchema.index({ 'weekly.weekKey': 1, 'weekly.msgs': -1 });

const globalStateSchema = new mongoose.Schema({
  _id: { type: String, default: 'main' },
  vault: { type: Number, default: 0 },
  auctionIndex: { type: Number, default: 0 },
  auction: {
    cardId: String,
    basePrice: Number,
    highestBid: { type: Number, default: 0 },
    highestBidderId: { type: String, default: null },
    highestBidderName: { type: String, default: null },
    endsAt: Number,
  },
});

const tradeSchema = new mongoose.Schema(
  {
    listingId: { type: String, required: true, unique: true },
    cardId: { type: String, required: true },
    sellerId: { type: String, required: true },
    sellerName: { type: String, required: true },
    price: { type: Number, required: true },
  },
  { timestamps: true }
);

const Guild = mongoose.model('Guild', guildSchema);
const User = mongoose.model('User', userSchema);
const GlobalState = mongoose.model('GlobalState', globalStateSchema);
const Trade = mongoose.model('Trade', tradeSchema);

// --- Helpers ---
const esc = (s = '') =>
  String(s).replace(/&/g, '&').replace(/</g, '<').replace(/>/g, '>');
const fmt = (n) => Number(n || 0).toLocaleString('en-US');
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const getTodayIST = () =>
  new Date().toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });

function trimName(str = 'Player', max = 16) {
  const chars = Array.from(String(str || 'Player').replace(/\s+/g, ' ').trim());
  if (chars.length <= max) return chars.join('');
  return chars.slice(0, max - 1).join('') + '…';
}

function getTimestampIST() {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(new Date());
  const get = (t) => parts.find((p) => p.type === t)?.value || '00';
  return `${get('day')}-${get('month')}-${get('year')} ${get('hour')}:${get('minute')} IST`;
}

function getTimeUntilMidnightIST() {
  const parts = new Intl.DateTimeFormat('en-GB', {
    timeZone: 'Asia/Kolkata',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).formatToParts(new Date());
  const h = Number(parts.find((p) => p.type === 'hour')?.value || 0);
  const m = Number(parts.find((p) => p.type === 'minute')?.value || 0);
  const totalMinsLeft = Math.max(1, 24 * 60 - (h * 60 + m));
  const hrs = Math.floor(totalMinsLeft / 60);
  const mins = totalMinsLeft % 60;
  return hrs > 0 ? `${hrs}h ${mins}m` : `${mins}m`;
}

function getWeekKeyIST() {
  const istDateStr = getTodayIST();
  const [y, m, d] = istDateStr.split('-').map(Number);
  const date = new Date(Date.UTC(y, m - 1, d));
  const dayNum = date.getUTCDay() || 7;
  date.setUTCDate(date.getUTCDate() + 4 - dayNum);
  const yearStart = new Date(Date.UTC(date.getUTCFullYear(), 0, 1));
  const weekNo = Math.ceil((((date - yearStart) / 86400000) + 1) / 7);
  return `${date.getUTCFullYear()}-W${String(weekNo).padStart(2, '0')}`;
}

function findCard(cardId) {
  return ANIME_CARDS.find((c) => c.id.toUpperCase() === String(cardId).toUpperCase());
}

function getLevelInfo(totalXp = 0) {
  let level = 1;
  let neededXp = 100;
  let remaining = Math.max(0, Number(totalXp) || 0);

  while (remaining >= neededXp) {
    remaining -= neededXp;
    level += 1;
    neededXp *= 2;
  }

  return { level, currentXp: remaining, neededXp };
}

function getTitle() {
  return 'None';
}

function getDisplayTitle(user) {
  if (user?.equippedTitle) {
    const found = STORE_TITLES.find((t) => t.id === user.equippedTitle);
    if (found) return `${found.emoji} ${found.name}`;
  }
  return getTitle();
}

function formatWinRate(wins = 0, losses = 0) {
  const w = Number(wins || 0);
  const l = Number(losses || 0);
  const total = w + l;
  const pct = total > 0 ? `${Math.round((w / total) * 100)}%` : '—';
  return `${w}W / ${l}L · ${pct}`;
}

function buildProgressBar(current, needed, size = 10) {
  const ratio = needed > 0 ? Math.min(1, Math.max(0, current / needed)) : 0;
  const filled = Math.round(ratio * size);
  const pct = Math.round(ratio * 100);
  return `${'▰'.repeat(filled)}${'▱'.repeat(size - filled)} <b>${pct}%</b>`;
}

function rankBadge(i) {
  if (i === 0) return '🥇';
  if (i === 1) return '🥈';
  if (i === 2) return '🥉';
  return `<code>#${String(i + 1).padStart(2, '0')}</code>`;
}

async function safeEdit(ctx, text, keyboard, toast = '↻ Live data updated!') {
  try {
    await ctx.editMessageText(text, {
      parse_mode: 'HTML',
      ...(keyboard ? { reply_markup: keyboard.reply_markup } : {}),
    });
    touchCallbackMessage(ctx);
    await ctx.answerCbQuery(toast);
  } catch (err) {
    if (String(err.message).includes('message is not modified')) {
      touchCallbackMessage(ctx);
      await ctx.answerCbQuery('✅ Already isi page par hain!');
    } else {
      await ctx.answerCbQuery();
    }
  }
}

async function getUser(tgUser) {
  const telegramId = String(tgUser.id);
  const today = getTodayIST();
  const thisWeek = getWeekKeyIST();
  const cleanName = tgUser.first_name || 'Player';
  const cleanUname = (tgUser.username || '').toLowerCase();

  let user = await User.findOne({ telegramId });
  if (!user) {
    user = await User.create({
      telegramId,
      name: cleanName,
      username: cleanUname,
      balance: CONFIG.START_BALANCE,
      xp: 0,
      daily: {
        date: today,
        checkedIn: false,
        diceUsed: 0,
        jackpotUsed: 0,
        quizUsed: 0,
        attackUsed: 0,
        msgs: 0,
      },
      weekly: { weekKey: thisWeek, msgs: 0 },
    });
    return user;
  }

  let dirty = false;
  if (user.name !== cleanName) {
    user.name = cleanName;
    dirty = true;
  }
  if (cleanUname && user.username !== cleanUname) {
    user.username = cleanUname;
    dirty = true;
  }
  if (typeof user.xp !== 'number') {
    user.xp = 0;
    dirty = true;
  }
  if (typeof user.bidWins !== 'number') {
    user.bidWins = 0;
    dirty = true;
  }
  if (typeof user.bidLosses !== 'number') {
    user.bidLosses = 0;
    dirty = true;
  }
  if (typeof user.attackWins !== 'number') {
    user.attackWins = 0;
    dirty = true;
  }
  if (typeof user.attackLosses !== 'number') {
    user.attackLosses = 0;
    dirty = true;
  }
  if (!Array.isArray(user.ownedTitles)) {
    user.ownedTitles = [];
    dirty = true;
  }
  if (typeof user.equippedTitle !== 'string') {
    user.equippedTitle = '';
    dirty = true;
  }
  if (!Array.isArray(user.inventory)) {
    user.inventory = [];
    dirty = true;
  }
  if (!user.daily || user.daily.date !== today) {
    user.daily = {
      date: today,
      checkedIn: false,
      diceUsed: 0,
      jackpotUsed: 0,
      quizUsed: 0,
      attackUsed: 0,
      msgs: 0,
    };
    dirty = true;
  } else {
    if (typeof user.daily.msgs !== 'number') {
      user.daily.msgs = 0;
      dirty = true;
    }
    if (typeof user.daily.attackUsed !== 'number') {
      user.daily.attackUsed = 0;
      dirty = true;
    }
  }
  if (!user.weekly || user.weekly.weekKey !== thisWeek) {
    user.weekly = { weekKey: thisWeek, msgs: 0 };
    dirty = true;
  } else if (typeof user.weekly.msgs !== 'number') {
    user.weekly.msgs = 0;
    dirty = true;
  }
  if (dirty) await user.save();
  return user;
}

async function getGlobalRank(user) {
  const bal = Number(user.balance || 0);
  const xp = Number(user.xp || 0);
  const aheadCount = await User.countDocuments({
    ...EXCLUDED_USER_FILTER,
    $or: [{ balance: { $gt: bal } }, { balance: bal, xp: { $gt: xp } }],
  });
  return aheadCount + 1;
}

async function getLevelRank(user) {
  const xp = Number(user.xp || 0);
  const bal = Number(user.balance || 0);
  const aheadCount = await User.countDocuments({
    ...EXCLUDED_USER_FILTER,
    $or: [{ xp: { $gt: xp } }, { xp, balance: { $gt: bal } }],
  });
  return aheadCount + 1;
}

// --- Global State Helper ---
async function getGlobalState() {
  let state = await GlobalState.findById('main');
  if (!state) {
    state = await GlobalState.create({ _id: 'main', vault: 0, auctionIndex: 0 });
  }
  return state;
}

// Active in-memory game & session maps
const activeMines = new Map();
const activeAttacks = new Map();
const activeQuizzes = new Map();
const activeTransfers = new Map();
const activeGuildInvites = new Map();
const activeLocks = new Set();
const msgCooldown = new Map();

// --- Guild Helpers ---
function getGuildTitleObj(guild) {
  return GUILD_TITLES.find((t) => t.id === guild?.guildTitleId) || GUILD_TITLES[0];
}

function getGuildOwnedTitles(guild) {
  const set = new Set(Array.isArray(guild?.ownedTitles) ? guild.ownedTitles : ['GT1']);
  set.add('GT1');
  return set;
}

function getGuildRoleLabel(guild, userId) {
  const uid = String(userId);
  if (String(guild.leaderId) === uid) return '👑 Leader';
  if ((guild.viceLeaderIds || []).includes(uid)) return '⚡ Vice-Leader';
  return '🛡️ Member';
}

function cleanupExpiredGuildInvites() {
  const now = Date.now();
  for (const [id, inv] of activeGuildInvites.entries()) {
    if (now - inv.createdAt >= CONFIG.GUILD_INVITE_EXPIRE_MS) {
      activeGuildInvites.delete(id);
    }
  }
}

async function buildGuildPanelView(guild, actorId) {
  const members = await User.find({ guildId: guild._id, ...EXCLUDED_USER_FILTER })
    .sort({ balance: -1 })
    .lean();

  const totalMoney = members.reduce((sum, m) => sum + Number(m.balance || 0), 0);
  const totalXp = members.reduce((sum, m) => sum + Number(m.xp || 0), 0);
  const lv = getLevelInfo(totalXp);
  const gTitle = getGuildTitleObj(guild);
  const actorRole = getGuildRoleLabel(guild, actorId);
  const isLeader = String(guild.leaderId) === String(actorId);

  const rosterLines = members.length
    ? members.map((m, idx) => {
        const rLabel = getGuildRoleLabel(guild, m.telegramId);
        const uTag = m.username ? `<code>@${esc(m.username)}</code>` : `<code>#${m.telegramId}</code>`;
        return `${idx + 1}. ${rLabel} <b>${esc(trimName(m.name, 14))}</b> ${uTag} · <code>$${fmt(m.balance)}</code>`;
      })
    : ['<i>No members</i>'];

  const text =
    `『 ${guild.emoji || '🛡️'} <b>${sb(guild.name.toUpperCase())}</b> 』\n` +
    `${TOP_DIV}\n` +
    `▸ <b>${sc('guild title')}</b> › ${gTitle.emoji} <b>${esc(gTitle.name)}</b>\n` +
    `▸ <b>${sc('level')}</b> › Lv. ${lv.level} <i>(${fmt(lv.currentXp)}/${fmt(lv.neededXp)} XP)</i>\n` +
    `${buildProgressBar(lv.currentXp, lv.neededXp)}\n` +
    `▸ <b>${sc('your role')}</b> › <b>${actorRole}</b>\n` +
    `▸ <b>${sc('members')}</b> › <code>${members.length}/${CONFIG.GUILD_MAX_MEMBERS}</code>\n` +
    `▸ <b>${sc('combined $')}</b> › <b>$${fmt(totalMoney)}</b>\n` +
    `${MID_DIV}\n` +
    `<b>${sc('member roster')}</b>\n` +
    `<blockquote>${rosterLines.join('\n')}</blockquote>\n` +
    `${MID_DIV}\n` +
    `<i>Invite:</i> <code>/guild invite @user</code> <i>(ya reply/ID)</i>`;

  const rows = [
    [Markup.button.callback(`✦ 🏅 ${sc('guild titles')} ✦`, `gld_titles_${guild._id}`)],
  ];

  if (isLeader) {
    rows.push([Markup.button.callback(`✦ ⚙️ ${sc('manage roles')} ✦`, `gld_roles_${guild._id}_0`)]);
    rows.push([Markup.button.callback(`🗑️ ${sc('disband guild')}`, `gld_disband_${guild._id}`)]);
  } else {
    rows.push([Markup.button.callback(`🚪 ${sc('leave guild')}`, `gld_leave_${guild._id}`)]);
  }

  rows.push([Markup.button.callback(`↻ ${sc('refresh')}`, `gld_panel_${guild._id}`)]);
  return { text, keyboard: Markup.inlineKeyboard(rows) };
}

function buildGuildTitlesView(guild, totalMoney, actorId) {
  const isLeader = String(guild.leaderId) === String(actorId);
  const currentId = guild.guildTitleId || 'GT1';
  const ownedSet = getGuildOwnedTitles(guild);

  const lines = GUILD_TITLES.map((t) => {
    const equipped = currentId === t.id;
    const owned = ownedSet.has(t.id);
    const badge = equipped ? '✅ EQUIPPED' : owned ? '🎒 OWNED' : '🔒 LOCKED';
    return `${t.emoji} <b>${esc(t.name)}</b> · Price <code>$${fmt(t.price)}</code> · <b>${badge}</b>`;
  });

  const text =
    `『 🏅 <b>${sb('GUILD TITLES')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `▸ <b>${sc('guild')}</b> › ${esc(guild.name)}\n` +
    `▸ <b>${sc('combined $')}</b> › <b>$${fmt(totalMoney)}</b>\n` +
    `${MID_DIV}\n` +
    `<blockquote>${lines.join('\n')}</blockquote>\n` +
    `${MID_DIV}\n` +
    `<i>${isLeader ? 'Leader chaaron titles me se buy ya equip kar sakta hai:' : 'Sirf Leader guild title buy/equip kar sakta hai.'}</i>`;

  const rows = [];
  if (isLeader) {
    for (let i = 0; i < GUILD_TITLES.length; i += 2) {
      const pair = GUILD_TITLES.slice(i, i + 2).map((t) => {
        const equipped = currentId === t.id;
        const owned = ownedSet.has(t.id);
        const label = equipped
          ? `• ${t.emoji} ${t.name}`
          : owned
            ? `Equip ${t.emoji} ${t.name}`
            : `Buy ${t.emoji} ${t.name} ($${fmt(t.price)})`;
        const cb = owned
          ? `gld_settitle_${guild._id}_${t.id}`
          : `gld_buytitle_${guild._id}_${t.id}`;
        return Markup.button.callback(label, cb);
      });
      rows.push(pair);
    }
  }
  rows.push([Markup.button.callback(`‹ ${sc('back to guild')}`, `gld_panel_${guild._id}`)]);
  return { text, keyboard: Markup.inlineKeyboard(rows) };
}

async function buildGuildRolesView(guild, page = 0) {
  const members = await User.find({ guildId: guild._id, ...EXCLUDED_USER_FILTER })
    .sort({ balance: -1 })
    .lean();

  const perPage = 4;
  const totalPages = Math.max(1, Math.ceil(members.length / perPage));
  const p = Math.max(0, Math.min(page, totalPages - 1));
  const slice = members.slice(p * perPage, p * perPage + perPage);

  const text =
    `『 ⚙️ <b>${sb('MANAGE ROLES')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `▸ <b>${sc('guild')}</b> › ${esc(guild.name)} (<code>${members.length}/${CONFIG.GUILD_MAX_MEMBERS}</code>)\n` +
    `<i>10 members me kisi ko bhi Leader, Vice-Leader ya Kick karein:</i>\n` +
    `${MID_DIV}\n` +
    `<i>Page ${p + 1}/${totalPages}</i>`;

  const rows = [];
  for (const m of slice) {
    const isLdr = String(guild.leaderId) === String(m.telegramId);
    const isVice = (guild.viceLeaderIds || []).includes(String(m.telegramId));
    const nameShort = trimName(m.name, 10);

    if (isLdr) {
      rows.push([Markup.button.callback(`👑 ${nameShort} (Leader)`, `gld_noop`)]);
    } else {
      rows.push([
        Markup.button.callback(
          isVice ? `⬇️ Demote ${nameShort}` : `⚡ Vice ${nameShort}`,
          `gld_vice_${guild._id}_${m.telegramId}_${p}`
        ),
        Markup.button.callback(`👑 Leader ${nameShort}`, `gld_lead_${guild._id}_${m.telegramId}`),
        Markup.button.callback(`✕ Kick`, `gld_kick_${guild._id}_${m.telegramId}_${p}`),
      ]);
    }
  }

  if (totalPages > 1) {
    rows.push([
      Markup.button.callback('‹ Prev', `gld_roles_${guild._id}_${p === 0 ? totalPages - 1 : p - 1}`),
      Markup.button.callback('Next ›', `gld_roles_${guild._id}_${(p + 1) % totalPages}`),
    ]);
  }
  rows.push([Markup.button.callback(`‹ ${sc('back to guild')}`, `gld_panel_${guild._id}`)]);

  return { text, keyboard: Markup.inlineKeyboard(rows) };
}

// --- Attack Helpers ---
async function cleanupExpiredDuels() {
  const now = Date.now();
  const expiredPending = [];
  const expiredPlaying = [];

  for (const duel of activeAttacks.values()) {
    if (duel.status === 'pending' && now - duel.createdAt >= CONFIG.ATTACK_PENDING_EXPIRE_MS) {
      duel.status = 'expired';
      activeAttacks.delete(duel.id);
      expiredPending.push(duel);
    } else if (
      duel.status === 'playing' &&
      !duel.rolling &&
      now - (duel.lastActionAt || duel.createdAt) >= CONFIG.ATTACK_PLAY_TIMEOUT_MS
    ) {
      duel.status = 'expired';
      activeAttacks.delete(duel.id);
      expiredPlaying.push(duel);
    }
  }

  for (const duel of expiredPending) {
    if (duel.chatId && duel.msgId) {
      bot.telegram
        .editMessageText(
          duel.chatId,
          duel.msgId,
          undefined,
          `『 ⌛ <b>${sb('DUEL EXPIRED')}</b> 』\n${MID_DIV}\n<i>${esc(trimName(duel.p2Name, 16))} ne time par respond nahi kiya — limit & balance safe.</i>`,
          { parse_mode: 'HTML' }
        )
        .catch(() => {});
    }
  }

  for (const duel of expiredPlaying) {
    await Promise.all([
      User.updateOne({ telegramId: duel.p1Id }, { $inc: { balance: duel.p1Stake || 0 } }).catch(() => {}),
      User.updateOne({ telegramId: duel.p2Id }, { $inc: { balance: duel.p2Stake || 0 } }).catch(() => {}),
    ]);
    if (duel.chatId && duel.msgId) {
      bot.telegram
        .editMessageText(
          duel.chatId,
          duel.msgId,
          undefined,
          `『 ⌛ <b>${sb('DUEL TIMEOUT')}</b> 』\n${MID_DIV}\n<i>Inactivity ki wajah se duel band ho gaya — dono ke 25% stakes refund ho gaye.</i>`,
          { parse_mode: 'HTML' }
        )
        .catch(() => {});
    }
  }
}

function findUserActiveDuel(telegramId) {
  for (const duel of activeAttacks.values()) {
    if (duel.p1Id === telegramId || duel.p2Id === telegramId) {
      if (duel.status === 'pending' || duel.status === 'locking' || duel.status === 'playing') {
        return duel;
      }
    }
  }
  return null;
}

// --- Transfer Helpers ---
function getTransferTaxPctText() {
  const pct = Number(CONFIG.TRANSFER_TAX_PERCENT || 0);
  if (pct <= 0) return '0%';
  return `${Number.isInteger(pct * 100) ? pct * 100 : (pct * 100).toFixed(1)}%`;
}

function getTransferFee(amount) {
  const pct = Number(CONFIG.TRANSFER_TAX_PERCENT || 0);
  if (pct <= 0) return { tax: 0, label: 'Free (0%)' };
  const safeAmt = Math.max(0, Math.floor(Number(amount) || 0));
  const bps = Math.round(pct * 10000);
  const rawTax = Number((BigInt(safeAmt) * BigInt(bps)) / 10000n);
  const tax = Math.min(safeAmt, Math.max(0, rawTax));
  const pctText = getTransferTaxPctText();
  const label = tax > 0 ? `-$${fmt(tax)} (${pctText} → Vault)` : `$0 (${pctText})`;
  return { tax, label };
}

function findUserPendingTransfer(telegramId) {
  for (const txn of activeTransfers.values()) {
    if (txn.senderId === telegramId && txn.status === 'pending') {
      return txn;
    }
  }
  return null;
}

async function cleanupExpiredTransfers() {
  const now = Date.now();
  const expired = [];

  for (const txn of activeTransfers.values()) {
    if (txn.status === 'pending' && now - txn.createdAt >= CONFIG.TRANSFER_CONFIRM_EXPIRE_MS) {
      txn.status = 'expired';
      activeTransfers.delete(txn.id);
      expired.push(txn);
    }
  }

  for (const txn of expired) {
    if (txn.chatId && txn.msgId) {
      clearAutoDelete(txn.chatId, txn.msgId);
      bot.telegram
        .editMessageText(
          txn.chatId,
          txn.msgId,
          undefined,
          `『 ⌛ <b>${sb('TRANSFER EXPIRED')}</b> 』\n${MID_DIV}\n<i><code>#${txn.id}</code> · 2 min me confirm nahi hua — koi $ nahi kata.</i>`,
          { parse_mode: 'HTML' }
        )
        .then(() => scheduleAutoDelete(txn.chatId, txn.msgId))
        .catch(() => {});
    }
  }
}

// ==========================================
// 1. /start — REAL-TIME DASHBOARD + GUILD DEEP LINK
// ==========================================
async function buildStartMessage(user, botUsername) {
  const thisWeek = getWeekKeyIST();
  const weeklyMsgs = user.weekly?.weekKey === thisWeek ? (user.weekly.msgs || 0) : 0;

  const [pos, totalUsers] = await Promise.all([
    getGlobalRank(user),
    User.countDocuments(EXCLUDED_USER_FILTER),
  ]);
  const lv = getLevelInfo(user.xp);

  const text =
    `● <b>${sb('ANIVERSE ARENA')}</b>\n` +
    `${TOP_DIV}\n` +
    `<i>Welcome ${esc(user.name)} — the multiverse arena starts right here.</i>\n` +
    `➤ <b>${sc('level')}</b> › Lv. ${lv.level} <i>(${fmt(lv.currentXp)}/${fmt(lv.neededXp)} XP)</i>\n` +
    `➤ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>\n` +
    `➤ <b>${sc('global')}</b> › #${pos} / ${totalUsers}\n` +
    `➤ <b>${sc('cards')}</b> › ${user.cards.length} owned\n` +
    `➤ <b>${sc('record')}</b> › ${user.wins}W / ${user.losses}L <i>(${weeklyMsgs} wk msgs)</i>\n` +
    `${MID_DIV}\n` +
    `💬 <b>${sc('how to play')}</b>\n` +
    `<blockquote>• Claim daily <b>$1,000</b> free with /checkin\n` +
    `• Play /dice, /jackpot, /bid & /quiz to grow your <b>$</b> & <b>Level</b>\n` +
    `• Shop anime titles in /store & manage /guild in DM\n` +
    `• /auction & /trade — <i>coming soon!</i></blockquote>\n` +
    `${MID_DIV}\n` +
    `⚔️ <b>${sc('explore')}</b>\n` +
    `🎁 /checkin · 🎲 /dice · 🎰 /jackpot\n` +
    `💣 /bid · ⚔️ /attack · 🧠 /quiz\n` +
    `🛡️ /guild · 🛍️ /store · 💸 /transfer\n` +
    `🏛️ /auction <i>(soon)</i> · 🛒 /trade <i>(soon)</i>\n` +
    `👤 /rank · 🏆 /leaderboard · 📖 /guide`;

  const rows = [
    [
      Markup.button.callback(`✦ ${sc('guide')} ✦`, 'act_guide'),
      Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
    ],
    [
      Markup.button.callback(`✦ 🎁 ${sc('check-in')} ✦`, 'act_checkin'),
      Markup.button.callback(`✦ 🛍️ ${sc('store')} ✦`, 'act_store'),
    ],
    [
      Markup.button.callback(`✦ 🏛️ ${sc('auction')} · ${sc('soon')} ✦`, 'act_auction'),
      Markup.button.callback(`✦ 🛒 ${sc('trade')} · ${sc('soon')} ✦`, 'act_trade'),
    ],
    [
      Markup.button.callback(`✦ 💣 ${sc('play bid')} ✦`, 'act_open_bid'),
      Markup.button.callback(`✦ 🧠 ${sc('play quiz')} ✦`, 'act_open_quiz'),
    ],
    [
      Markup.button.callback(`✦ 🏆 ${sc('leaderboard')} ✦`, 'act_lb'),
      Markup.button.callback(`↻ ${sc('refresh')}`, `ref_start_${user.telegramId}`),
    ],
  ];

  if (botUsername) {
    rows.push([
      Markup.button.url(`✦ 🛡️ ${sc('go to anime chat bot')} ✦`, `https://t.me/${botUsername}?start=guild`),
      Markup.button.url(`✦ + ${sc('add to group')} ✦`, `https://t.me/${botUsername}?startgroup=true`),
    ]);
  }

  return { text, keyboard: Markup.inlineKeyboard(rows) };
}

bot.start(async (ctx) => {
  if (isAnonymousGroupActor(ctx)) {
    const sent = await ctx.reply('⚠️ Group anonymous mode me commands nahi chalte — apni personal profile se `/start` karein.');
    return trackBotMessage(sent);
  }
  const user = await getUser(ctx.from);
  const payload = (ctx.message.text.trim().split(/\s+/)[1] || '').toLowerCase();

  if (payload === 'guild' && ctx.chat.type === 'private') {
    if (user.guildId) {
      const guild = await Guild.findById(user.guildId);
      if (guild) {
        const { text, keyboard } = await buildGuildPanelView(guild, user.telegramId);
        const sent = await ctx.reply(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup });
        return trackBotMessage(sent);
      }
    }
    const sent = await ctx.reply(
      `『 🛡️ <b>${sb('GUILD SYSTEM')}</b> 』\n` +
        `${TOP_DIV}\n` +
        `<i>Aap abhi kisi guild me nahi hain.</i>\n` +
        `▸ <b>${sc('create cost')}</b> › <code>$${fmt(CONFIG.GUILD_CREATE_COST)}</code>\n` +
        `▸ <b>${sc('max members')}</b> › <code>${CONFIG.GUILD_MAX_MEMBERS}</code>\n` +
        `▸ <b>${sc('ranking')}</b> › <i>Members ka combined $</i>\n` +
        `${MID_DIV}\n` +
        `Create: <code>/guild create DragonClan</code>`,
      { parse_mode: 'HTML' }
    );
    return trackBotMessage(sent);
  }

  const { text, keyboard } = await buildStartMessage(user, ctx.botInfo?.username);
  const sent = await ctx.reply(text, {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
    reply_markup: keyboard.reply_markup,
  });
  trackBotMessage(sent);
});

bot.action(/^ref_start_(\d+)$/, async (ctx) => {
  if (String(ctx.from.id) !== ctx.match[1]) {
    return ctx.answerCbQuery('Apna khud ka /start open karein!', { show_alert: true });
  }
  const user = await getUser(ctx.from);
  const { text, keyboard } = await buildStartMessage(user, ctx.botInfo?.username);
  await safeEdit(ctx, text, keyboard);
});

// ==========================================
// 2. /rank — CLEAN LIVE DP PROFILE CARD
// ==========================================
async function buildRankData(user) {
  const today = getTodayIST();
  const thisWeek = getWeekKeyIST();
  const todayMsgs = user.daily?.date === today ? (user.daily.msgs || 0) : 0;
  const weeklyMsgs = user.weekly?.weekKey === thisWeek ? (user.weekly.msgs || 0) : 0;

  const [pos, totalUsers, todayHigher, weeklyHigher] = await Promise.all([
    getGlobalRank(user),
    User.countDocuments(EXCLUDED_USER_FILTER),
    todayMsgs > 0
      ? User.countDocuments({ ...EXCLUDED_USER_FILTER, 'daily.date': today, 'daily.msgs': { $gt: todayMsgs } })
      : Promise.resolve(null),
    weeklyMsgs > 0
      ? User.countDocuments({ ...EXCLUDED_USER_FILTER, 'weekly.weekKey': thisWeek, 'weekly.msgs': { $gt: weeklyMsgs } })
      : Promise.resolve(null),
  ]);

  const lv = getLevelInfo(user.xp);
  const title = getDisplayTitle(user);
  const bar = buildProgressBar(lv.currentXp, lv.neededXp);

  const bidStats = formatWinRate(user.bidWins || 0, user.bidLosses || 0);
  const attackStats = formatWinRate(user.attackWins || 0, user.attackLosses || 0);

  const usernameText = user.username ? `@${esc(user.username)}` : 'None';
  const todayRankText = todayHigher !== null ? `Rank #${todayHigher + 1}` : 'Unranked';
  const weeklyRankText = weeklyHigher !== null ? `Rank #${weeklyHigher + 1}` : 'Unranked';
  const displayName = esc(sb((user.name || 'PLAYER').toUpperCase()));

  const text =
    `《 ⚡ <b>${displayName}</b> 》\n` +
    `${TOP_DIV}\n` +
    `<b>${sc('id')}</b> <code>${user.telegramId}</code>\n` +
    `➤ <b>${sc('user')}</b> › ${usernameText}\n` +
    `➤ <b>${sc('title')}</b> › ${esc(title)}\n` +
    `➤ <b>${sc('global')}</b> › #${pos} / ${totalUsers}\n` +
    `${MID_DIV}\n` +
    `➤ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>\n` +
    `➤ <b>${sc('cards')}</b> › ${user.cards?.length || 0} owned\n` +
    `➤ <b>${sc('bid winning')}</b> › ${bidStats}\n` +
    `➤ <b>${sc('attack winning')}</b> › ${attackStats}\n` +
    `${MID_DIV}\n` +
    `➤ <b>${sc('level')}</b> › Lv. ${lv.level} <i>(${fmt(lv.currentXp)}/${fmt(lv.neededXp)} XP)</i>\n` +
    `${bar}\n` +
    `${MID_DIV}\n` +
    `➤ <b>${sc('today')}</b> › <code>${todayMsgs}</code> msgs · <i>${todayRankText}</i>\n` +
    `➤ <b>${sc('weekly')}</b> › <code>${weeklyMsgs}</code> msgs · <i>${weeklyRankText}</i>\n` +
    `${MID_DIV}\n` +
    `<i>${sc('aniverse arena · live profile')}</i>`;

  const keyboard = Markup.inlineKeyboard([
    [
      Markup.button.callback(`✦ 🃏 ${sc('cards')} (${user.cards?.length || 0}) ✦`, `rank_cards_${user.telegramId}`),
      Markup.button.callback(`✦ 🛍️ ${sc('store')} ✦`, 'act_store'),
    ],
    [
      Markup.button.callback(`✦ 🏆 ${sc('top')} ✦`, 'act_lb'),
      Markup.button.callback(`↻ ${sc('refresh')}`, `ref_rank_${user.telegramId}`),
    ],
  ]);

  return { text, keyboard };
}

async function sendRankCard(ctx, targetUser) {
  const { text, keyboard } = await buildRankData(targetUser);
  const replyOpts = {
    parse_mode: 'HTML',
    reply_markup: keyboard.reply_markup,
    ...(ctx.message?.message_id
      ? { reply_parameters: { message_id: ctx.message.message_id } }
      : {}),
  };

  try {
    const photos = await ctx.telegram.getUserProfilePhotos(Number(targetUser.telegramId), 0, 1);
    if (photos.total_count > 0 && photos.photos?.[0]?.length > 0) {
      const sizes = photos.photos[0];
      const bestPhotoId = sizes[sizes.length - 1].file_id;
      const sent = await ctx.replyWithPhoto(bestPhotoId, { caption: text, ...replyOpts });
      return trackBotMessage(sent);
    }
  } catch (_) {}

  const sent = await ctx.reply(text, replyOpts);
  return trackBotMessage(sent);
}

bot.command('rank', async (ctx) => {
  const parts = ctx.message.text.trim().split(/\s+/);
  const arg = (parts[1] || '').trim();
  let targetUser = null;

  if (ctx.message.reply_to_message?.from && !ctx.message.reply_to_message.from.is_bot) {
    if (String(ctx.message.reply_to_message.from.id) === ANON_GROUP_ID) {
      const sent = await ctx.reply('❌ Anonymous group ka rank card nahi banta.');
      return trackBotMessage(sent);
    }
    targetUser = await getUser(ctx.message.reply_to_message.from);
  } else if (arg.startsWith('@')) {
    const uname = arg.slice(1).toLowerCase();
    if (uname === 'groupanonymousbot') {
      const sent = await ctx.reply('❌ Anonymous group ka rank card nahi banta.');
      return trackBotMessage(sent);
    }
    targetUser = await User.findOne({ username: uname, ...EXCLUDED_USER_FILTER });
    if (!targetUser) {
      const sent = await ctx.reply('❌ Ye user abhi bot me registered nahi hai.');
      return trackBotMessage(sent);
    }
  } else if (/^\d+$/.test(arg)) {
    if (arg === ANON_GROUP_ID) {
      const sent = await ctx.reply('❌ Anonymous group ka rank card nahi banta.');
      return trackBotMessage(sent);
    }
    targetUser = await User.findOne({ telegramId: arg, ...EXCLUDED_USER_FILTER });
    if (!targetUser) {
      const sent = await ctx.reply('❌ Ye Telegram ID bot me registered nahi hai.');
      return trackBotMessage(sent);
    }
  } else {
    if (isAnonymousGroupActor(ctx)) {
      const sent = await ctx.reply('⚠️ Group anonymous mode me /rank nahi chalega — apni profile se try karein.');
      return trackBotMessage(sent);
    }
    targetUser = await getUser(ctx.from);
  }

  await sendRankCard(ctx, targetUser);
});

bot.action('act_rank', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) {
    return ctx.answerCbQuery('Anonymous group profile supported nahi hai.', { show_alert: true });
  }
  const user = await getUser(ctx.from);
  await ctx.answerCbQuery();
  await sendRankCard(ctx, user);
});

bot.action(/^ref_rank_(\d+)$/, async (ctx) => {
  if (ctx.match[1] === ANON_GROUP_ID) {
    return ctx.answerCbQuery('Invalid profile.', { show_alert: true });
  }
  const user = await User.findOne({ telegramId: ctx.match[1] });
  if (!user) return ctx.answerCbQuery('User not found.', { show_alert: true });

  const { text, keyboard } = await buildRankData(user);
  const isPhoto = Boolean(ctx.callbackQuery?.message?.photo?.length);

  try {
    if (isPhoto) {
      await ctx.editMessageCaption(text, {
        parse_mode: 'HTML',
        reply_markup: keyboard.reply_markup,
      });
    } else {
      await ctx.editMessageText(text, {
        parse_mode: 'HTML',
        reply_markup: keyboard.reply_markup,
      });
    }
    touchCallbackMessage(ctx);
    await ctx.answerCbQuery('↻ Live data updated!');
  } catch (err) {
    if (String(err.message).includes('message is not modified')) {
      touchCallbackMessage(ctx);
      await ctx.answerCbQuery('✅ Data already latest hai!');
    } else {
      await ctx.answerCbQuery();
    }
  }
});

bot.action(/^rank_cards_(\d+)$/, async (ctx) => {
  const [user, listedTrades] = await Promise.all([
    User.findOne({ telegramId: ctx.match[1] }),
    Trade.find({ sellerId: ctx.match[1] }).lean(),
  ]);
  if (!user) return ctx.answerCbQuery('User not found.', { show_alert: true });
  touchCallbackMessage(ctx);
  await ctx.answerCbQuery();

  const counts = {};
  for (const cid of user.cards || []) {
    counts[cid] = (counts[cid] || 0) + 1;
  }

  const list = Object.keys(counts).length
    ? Object.entries(counts)
        .map(([cid, qty]) => {
          const c = findCard(cid);
          const qtyTag = qty > 1 ? ` <b>x${qty}</b>` : '';
          return c
            ? `${c.emoji} <b>${esc(c.name)}</b> (<code>${c.id}</code>)${qtyTag}\n   <i>${esc(c.anime)} · ⭐ ${c.rarity}</i>`
            : `🃏 <code>${esc(cid)}</code>${qtyTag}`;
        })
        .join('\n')
    : '<i>Abhi koi card own nahi kiya hai. /auction & /trade jald aa rahe hain!</i>';

  const tradeNote = listedTrades.length
    ? `\n🛒 <i>In Trade Market: ${listedTrades.length} listed</i>\n`
    : '\n';

  const sent = await ctx.reply(
    `🃏 <b>${esc(sb((user.name || 'PLAYER').toUpperCase()))} — ${sc('cards')} (${(user.cards || []).length})</b>\n` +
      `${MID_DIV}\n` +
      `${list}${tradeNote}` +
      `${MID_DIV}\n` +
      `<i>Trade Market:</i> <b>${sc('coming soon')}</b>`,
    { parse_mode: 'HTML' }
  );
  trackBotMessage(sent);
});

// ==========================================
// 3. /leaderboard — 3-PAGE GLOBAL LIVE BOARD
// ==========================================
function buildLeaderboardKeyboard(page) {
  const prevPage = page === 1 ? 3 : page - 1;
  const nextPage = page === 3 ? 1 : page + 1;

  return Markup.inlineKeyboard([
    [
      Markup.button.callback(`✦ ‹ ${sc('prev')} ✦`, `lb_p_${prevPage}`),
      Markup.button.callback(`↻ ${sc('page')} ${page}/3`, `lb_p_${page}`),
      Markup.button.callback(`✦ ${sc('next')} › ✦`, `lb_p_${nextPage}`),
    ],
    [
      Markup.button.callback(page === 1 ? `• 💰 ${sc('rich')}` : `💰 ${sc('rich')}`, 'lb_p_1'),
      Markup.button.callback(page === 2 ? `• 🛡️ ${sc('guild')}` : `🛡️ ${sc('guild')}`, 'lb_p_2'),
      Markup.button.callback(page === 3 ? `• ⚡ ${sc('level')}` : `⚡ ${sc('level')}`, 'lb_p_3'),
    ],
  ]);
}

async function buildLeaderboardView(pageNum = 1, callerId = null) {
  const page = [1, 2, 3].includes(Number(pageNum)) ? Number(pageNum) : 1;
  const ts = getTimestampIST();
  const keyboard = buildLeaderboardKeyboard(page);
  const validCaller = callerId && String(callerId) !== ANON_GROUP_ID;

  if (page === 1) {
    const [top10, totalUsers, state, caller] = await Promise.all([
      User.find(EXCLUDED_USER_FILTER).sort({ balance: -1, xp: -1 }).limit(10).lean(),
      User.countDocuments(EXCLUDED_USER_FILTER),
      getGlobalState(),
      validCaller ? User.findOne({ telegramId: String(callerId) }) : Promise.resolve(null),
    ]);

    const lines = top10.length
      ? top10.map(
          (u, i) =>
            `${rankBadge(i)} <b>${esc(trimName(u.name, 16))}</b> › <code>$${fmt(u.balance)}</code>`
        )
      : ['<i>Abhi koi player registered nahi hai.</i>'];

    const myPos = caller ? await getGlobalRank(caller) : '—';
    const myBal = caller ? caller.balance : 0;

    const text =
      `● 💰 <b>${sb('RICHEST LEADERBOARD')}</b>\n` +
      `${TOP_DIV}\n` +
      `<i>top 10 richest players globally</i>\n` +
      `${lines.join('\n')}\n` +
      `${MID_DIV}\n` +
      `📍 <b>${sc('your rank')}</b> › #${myPos} / ${totalUsers} · <code>$${fmt(myBal)}</code>\n` +
      `🏦 <b>${sc('global vault')}</b> › <code>$${fmt(state.vault)}</code>\n` +
      `<i>${sc('aniverse arena')} · ${ts}</i>`;

    return { text, keyboard };
  }

  if (page === 2) {
    const [guildStats, caller] = await Promise.all([
      Guild.aggregate([
        {
          $lookup: {
            from: 'users',
            let: { gid: '$_id' },
            pipeline: [
              {
                $match: {
                  $expr: { $eq: ['$guildId', '$$gid'] },
                  telegramId: { $ne: ANON_GROUP_ID },
                  username: { $ne: 'groupanonymousbot' },
                },
              },
            ],
            as: 'members',
          },
        },
        {
          $addFields: {
            memberCount: { $size: '$members' },
            combinedBalance: { $sum: '$members.balance' },
          },
        },
        { $sort: { combinedBalance: -1, memberCount: -1 } },
        { $project: { members: 0 } },
      ]),
      validCaller ? User.findOne({ telegramId: String(callerId) }).lean() : Promise.resolve(null),
    ]);

    const top10 = guildStats.slice(0, 10);
    const totalGuilds = guildStats.length;

    const lines = top10.length
      ? top10.map((g, i) => {
          const gt = getGuildTitleObj(g);
          return (
            `${rankBadge(i)} ${g.emoji || '🛡️'} <b>${esc(trimName(g.name, 14))}</b> <i>(${gt.emoji} ${gt.name})</i>\n` +
            `     👥 ${g.memberCount}/${CONFIG.GUILD_MAX_MEMBERS} · <code>$${fmt(g.combinedBalance)}</code>`
          );
        })
      : [
          '<i>Abhi koi guild create nahi hui hai.</i>',
          '<i>DM me /guild create <name> se guild banayein!</i>',
        ];

    let myGuildLine = `📍 <b>${sc('your guild')}</b> › None`;
    if (caller?.guildId) {
      const idx = guildStats.findIndex((g) => String(g._id) === String(caller.guildId));
      if (idx !== -1) {
        const mg = guildStats[idx];
        myGuildLine = `📍 <b>${sc('your guild')}</b> › #${idx + 1} / ${totalGuilds} · <code>$${fmt(mg.combinedBalance)}</code>`;
      }
    }

    const text =
      `● 🛡️ <b>${sb('GUILD LEADERBOARD')}</b>\n` +
      `${TOP_DIV}\n` +
      `<i>ranked by combined members balance</i>\n` +
      `${lines.join('\n')}\n` +
      `${MID_DIV}\n` +
      `${myGuildLine}\n` +
      `🛡️ <b>${sc('total guilds')}</b> › ${totalGuilds}\n` +
      `<i>${sc('aniverse arena')} · ${ts}</i>`;

    return { text, keyboard };
  }

  const [top10, totalUsers, caller] = await Promise.all([
    User.find(EXCLUDED_USER_FILTER).sort({ xp: -1, balance: -1 }).limit(10).lean(),
    User.countDocuments(EXCLUDED_USER_FILTER),
    validCaller ? User.findOne({ telegramId: String(callerId) }) : Promise.resolve(null),
  ]);

  const lines = top10.length
    ? top10.map((u, i) => {
        const lv = getLevelInfo(u.xp);
        return (
          `${rankBadge(i)} <b>${esc(trimName(u.name, 14))}</b> › ` +
          `<b>Lv.${lv.level}</b> <i>(${fmt(u.xp || 0)} XP)</i>`
        );
      })
    : ['<i>Abhi koi player registered nahi hai.</i>'];

  const myLvPos = caller ? await getLevelRank(caller) : '—';
  const myLv = getLevelInfo(caller?.xp || 0);

  const text =
    `● ⚡ <b>${sb('LEVEL LEADERBOARD')}</b>\n` +
    `${TOP_DIV}\n` +
    `<i>top 10 players by level & xp</i>\n` +
    `${lines.join('\n')}\n` +
    `${MID_DIV}\n` +
    `📍 <b>${sc('your rank')}</b> › #${myLvPos} / ${totalUsers} · Lv.${myLv.level} <i>(${fmt(caller?.xp || 0)} XP)</i>\n` +
    `👥 <b>${sc('players')}</b> › ${totalUsers}\n` +
    `<i>${sc('aniverse arena')} · ${ts}</i>`;

  return { text, keyboard };
}

bot.command('leaderboard', async (ctx) => {
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  const arg = (ctx.message.text.trim().split(/\s+/)[1] || '').toLowerCase();
  let startPage = 1;
  if (arg === '2' || arg === 'guild' || arg === 'guilds') startPage = 2;
  if (arg === '3' || arg === 'level' || arg === 'xp') startPage = 3;

  const { text, keyboard } = await buildLeaderboardView(startPage, ctx.from.id);
  const sent = await ctx.reply(text, {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
    reply_markup: keyboard.reply_markup,
  });
  trackBotMessage(sent);
});

bot.action('act_lb', async (ctx) => {
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  touchCallbackMessage(ctx);
  await ctx.answerCbQuery();
  const { text, keyboard } = await buildLeaderboardView(1, ctx.from.id);
  const sent = await ctx.reply(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup });
  trackBotMessage(sent);
});

bot.action('ref_lb', async (ctx) => {
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  const { text, keyboard } = await buildLeaderboardView(1, ctx.from.id);
  await safeEdit(ctx, text, keyboard, '↻ Page 1/3 Updated!');
});

bot.action(/^lb_p_([123])$/, async (ctx) => {
  const page = Number(ctx.match[1]);
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  const { text, keyboard } = await buildLeaderboardView(page, ctx.from.id);
  await safeEdit(ctx, text, keyboard, `Page ${page}/3 · Live`);
});

// ==========================================
// 4. /checkin — DAILY $1,000 BONUS + 50 XP
// ==========================================
async function handleCheckin(tgUser) {
  const existing = await getUser(tgUser);
  const today = getTodayIST();
  const nextIn = getTimeUntilMidnightIST();
  const ts = getTimestampIST();

  const updated = await User.findOneAndUpdate(
    { telegramId: String(tgUser.id), 'daily.date': today, 'daily.checkedIn': false },
    {
      $set: { 'daily.checkedIn': true },
      $inc: { balance: CONFIG.CHECKIN_REWARD, xp: CONFIG.XP.CHECKIN },
    },
    { returnDocument: 'after' }
  );

  if (!updated) {
    const lv = getLevelInfo(existing.xp);
    const msg =
      `● ⏳ <b>${sb('ALREADY CLAIMED')}</b>\n` +
      `${TOP_DIV}\n` +
      `<i>${esc(trimName(existing.name, 18))} — aaj ka bonus pehle hi mil chuka hai.</i>\n` +
      `➤ <b>${sc('status')}</b> › ✅ Claimed Today\n` +
      `➤ <b>${sc('balance')}</b> › <code>$${fmt(existing.balance)}</code>\n` +
      `➤ <b>${sc('level')}</b> › Lv. ${lv.level} <i>(${fmt(lv.currentXp)}/${fmt(lv.neededXp)} XP)</i>\n` +
      `${MID_DIV}\n` +
      `⏳ <b>${sc('next claim')}</b> › <code>${nextIn}</code> <i>(12:00 AM IST)</i>\n` +
      `<i>${sc('aniverse arena')} · ${ts}</i>`;

    const keyboard = Markup.inlineKeyboard([
      [
        Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
        Markup.button.callback(`✦ 🏆 ${sc('top')} ✦`, 'act_lb'),
      ],
    ]);

    return { ok: false, msg, keyboard, nextIn };
  }

  const beforeLv = getLevelInfo(updated.xp - CONFIG.XP.CHECKIN);
  const lv = getLevelInfo(updated.xp);
  const bar = buildProgressBar(lv.currentXp, lv.neededXp);
  const levelUpLine =
    lv.level > beforeLv.level
      ? `\n🎉 <b>${sc('level up')}</b> › Lv. ${beforeLv.level} → <b>Lv. ${lv.level}</b>`
      : '';

  const msg =
    `● 🎁 <b>${sb('DAILY CHECK-IN')}</b>\n` +
    `${TOP_DIV}\n` +
    `<i>${esc(trimName(updated.name, 18))} — aaj ka daily bonus add ho gaya.</i>\n` +
    `➤ <b>${sc('reward')}</b> › <code>+$${fmt(CONFIG.CHECKIN_REWARD)}</code>\n` +
    `➤ <b>${sc('bonus xp')}</b> › <code>+${CONFIG.XP.CHECKIN} XP</code>\n` +
    `➤ <b>${sc('balance')}</b> › <code>$${fmt(updated.balance)}</code>\n` +
    `${MID_DIV}\n` +
    `➤ <b>${sc('level')}</b> › Lv. ${lv.level} <i>(${fmt(lv.currentXp)}/${fmt(lv.neededXp)} XP)</i>\n` +
    `${bar}${levelUpLine}\n` +
    `${MID_DIV}\n` +
    `⏳ <b>${sc('next claim')}</b> › <code>${nextIn}</code> <i>(12:00 AM IST)</i>\n` +
    `<i>${sc('aniverse arena')} · ${ts}</i>`;

  const keyboard = Markup.inlineKeyboard([
    [
      Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
      Markup.button.callback(`✦ 🏆 ${sc('top')} ✦`, 'act_lb'),
    ],
    [
      Markup.button.callback(`✦ 🛍️ ${sc('store')} ✦`, 'act_store'),
      Markup.button.callback(`✦ 💣 ${sc('play bid')} ✦`, 'act_open_bid'),
    ],
  ]);

  return { ok: true, msg, keyboard, nextIn };
}

bot.command('checkin', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return;
  const res = await handleCheckin(ctx.from);
  const sent = await ctx.reply(res.msg, {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
    reply_markup: res.keyboard.reply_markup,
  });
  trackBotMessage(sent);
});

bot.action('act_checkin', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return ctx.answerCbQuery('Anonymous group supported nahi hai.');
  touchCallbackMessage(ctx);
  const res = await handleCheckin(ctx.from);
  const alertText = res.ok
    ? `✅ +$${fmt(CONFIG.CHECKIN_REWARD)} & +${CONFIG.XP.CHECKIN} XP added!`
    : `⏳ Already claimed! Next in ${res.nextIn}`;
  await ctx.answerCbQuery(alertText, { show_alert: true });
  if (res.ok) {
    const sent = await ctx.reply(res.msg, {
      parse_mode: 'HTML',
      reply_markup: res.keyboard.reply_markup,
    });
    trackBotMessage(sent);
  }
});

// ==========================================
// 5. /guide — 4-PAGE INTERACTIVE GUIDE
// ==========================================
function buildGuideKeyboard(page) {
  const prevPage = page === 1 ? 4 : page - 1;
  const nextPage = page === 4 ? 1 : page + 1;

  return Markup.inlineKeyboard([
    [
      Markup.button.callback(`✦ ‹ ${sc('prev')} ✦`, `gd_p_${prevPage}`),
      Markup.button.callback(`${sc('page')} ${page}/4`, `gd_p_${page}`),
      Markup.button.callback(`✦ ${sc('next')} › ✦`, `gd_p_${nextPage}`),
    ],
    [
      Markup.button.callback(page === 1 ? `• 🏠 ${sc('start')}` : `🏠 ${sc('start')}`, 'gd_p_1'),
      Markup.button.callback(page === 2 ? `• 🎲 ${sc('games')}` : `🎲 ${sc('games')}`, 'gd_p_2'),
    ],
    [
      Markup.button.callback(page === 3 ? `• 🃏 ${sc('pvp & cards')}` : `🃏 ${sc('pvp & cards')}`, 'gd_p_3'),
      Markup.button.callback(page === 4 ? `• ⚡ ${sc('level & rules')}` : `⚡ ${sc('level & rules')}`, 'gd_p_4'),
    ],
  ]);
}

function buildGuideView(pageNum = 1) {
  const page = [1, 2, 3, 4].includes(Number(pageNum)) ? Number(pageNum) : 1;
  const keyboard = buildGuideKeyboard(page);

  if (page === 1) {
    const taxPct = getTransferTaxPctText();
    const text =
      `● 📖 <b>${sb('GUIDE — QUICK START')}</b>\n` +
      `${TOP_DIV}\n` +
      `<i>naye players ke liye easy start guide</i>\n\n` +
      `🚀 <b>${sc('shuru kaise karein')}</b>\n` +
      `<blockquote>1. <b>/checkin</b> se apna pehla <b>$1,000</b> & 50 XP lein\n` +
      `2. <b>/jackpot</b> aur <b>/quiz</b> khelkar balance badhayein\n` +
      `3. <b>/dice</b>, <b>/bid</b> & <b>/attack</b> se dollar multiply karein\n` +
      `4. <b>/store</b> se titles lein & <b>/guild</b> DM me manage karein</blockquote>\n` +
      `${MID_DIV}\n` +
      `📌 <b>${sc('core commands')}</b>\n` +
      `➤ <b>/start</b> › <i>main dashboard aur quick buttons</i>\n` +
      `➤ <b>/checkin</b> › <i>roz free</i> <code>$1,000</code> <i>+ 50 XP (1/day)</i>\n` +
      `➤ <b>/rank</b> › <i>DP profile, title, level & msg rank</i>\n` +
      `➤ <b>/store</b> › <i>10 anime titles, artifacts, auras & passes</i>\n` +
      `➤ <b>/transfer</b> › <i>unlimited $ bhejein (${taxPct} tax · min $${fmt(CONFIG.TRANSFER_MIN_AMOUNT)})</i>\n` +
      `➤ <b>/leaderboard</b> › <i>Top 10 (Richest · Guild · Level)</i>\n` +
      `${MID_DIV}\n` +
      `<i>${sc('aniverse arena · page 1/4')}</i>`;
    return { text, keyboard };
  }

  if (page === 2) {
    const qm = CONFIG.QUIZ_MULTIPLIERS;
    const bm = CONFIG.BID_MODES;
    const text =
      `● 🎲 <b>${sb('GUIDE — BETTING GAMES')}</b>\n` +
      `${TOP_DIV}\n` +
      `<i>dollar ($) earn aur multiply karne ke games</i>\n\n` +
      `🎲 <b>/dice 1000</b> · <i>${CONFIG.DICE_DAILY_LIMIT}/day · Min: $${fmt(CONFIG.DICE_MIN_BET)}</i>\n` +
      `<blockquote>Jo dice number aayega, bet utna multiply hoga\n` +
      `(1 = 1x same return · 2 = 2x ... 6 = 6x win!)</blockquote>\n\n` +
      `🎰 <b>/jackpot</b> · <i>${CONFIG.JACKPOT_DAILY_LIMIT}/day · Free spin</i>\n` +
      `<blockquote>3 anime icons roll honge:\n` +
      `3/3 match = <b>$50,000</b> · 2/3 match = <b>$20,000</b></blockquote>\n\n` +
      `🧠 <b>/quiz easy 1000</b> · <i>${CONFIG.QUIZ_DAILY_LIMIT}/day · Min: $${fmt(CONFIG.QUIZ_MIN_BET)}</i>\n` +
      `<blockquote>🟢 Easy: <b>${qm.easy}x</b> · 🟡 Med: <b>${qm.medium}x</b> · 🔴 Hard: <b>${qm.hard}x</b>\n` +
      `<i>Syntax:</i> <code>/quiz [easy|medium|hard] [amount]</code></blockquote>\n\n` +
      `💣 <b>/bid 1000 hard</b> · <i>Min: $${fmt(CONFIG.BID_MIN_BET)} · Max: $${fmt(CONFIG.BID_MAX_BET)}</i>\n` +
      `<blockquote>🟢 Easy (1 Bomb): <b>+${bm.easy.stepMult.toFixed(1)}×/gem</b>\n` +
      `🟡 Med (2 Bombs): <b>+${bm.medium.stepMult.toFixed(1)}×/gem</b>\n` +
      `🔴 Hard (3 Bombs): <b>+${bm.hard.stepMult.toFixed(1)}×/gem</b>\n` +
      `<i>Syntax:</i> <code>/bid [amount] [easy|medium|hard]</code></blockquote>\n` +
      `${MID_DIV}\n` +
      `<i>${sc('aniverse arena · page 2/4')}</i>`;
    return { text, keyboard };
  }

  if (page === 3) {
    const taxPct = getTransferTaxPctText();
    const { tax: exTax } = getTransferFee(10000);
    const exRecv = 10000 - exTax;
    const text =
      `● ⚔️ <b>${sb('GUIDE — PVP & GUILDS')}</b>\n` +
      `${TOP_DIV}\n` +
      `<i>doston se duel, transfer aur guilds</i>\n\n` +
      `⚔️ <b>/attack @user</b> · <i>${CONFIG.ATTACK_DAILY_LIMIT}/day · Min: $${fmt(CONFIG.ATTACK_MIN_BAL)}</i>\n` +
      `<blockquote>Reply ya <code>/attack @user</code> (accept hone par hi limit count).\n` +
      `Reject = <b>-5%</b> balance (Vault). 5 rounds dice (tie → Overtime);\n` +
      `winner steals <b>25%</b> of loser's total balance!</blockquote>\n\n` +
      `🛡️ <b>/guild</b> · <i>DM Management · Max ${CONFIG.GUILD_MAX_MEMBERS} Members</i>\n` +
      `<blockquote><code>/guild create Name</code> (<code>$${fmt(CONFIG.GUILD_CREATE_COST)}</code>) · <code>/guild invite @user</code>\n` +
      `Leaderboard ranking = sab members ka combined $!</blockquote>\n\n` +
      `💸 <b>/transfer @user 10000</b> · <i>Unlimited · Min: $${fmt(CONFIG.TRANSFER_MIN_AMOUNT)}</i>\n` +
      `<blockquote>Reply karke <code>/transfer 10000</code> bhi bhej sakte hain (<b>${taxPct} tax</b> → Vault).\n` +
      `Example: <code>$10,000</code> → Tax <code>$${fmt(exTax)}</code> · Receiver <code>$${fmt(exRecv)}</code>!</blockquote>\n\n` +
      `🏛️ <b>/auction</b> & 🛒 <b>/trade</b>\n` +
      `<blockquote><i>Coming Soon — naye updates me open honge.</i></blockquote>\n` +
      `${MID_DIV}\n` +
      `<i>${sc('aniverse arena · page 3/4')}</i>`;
    return { text, keyboard };
  }

  const text =
    `● ⚡ <b>${sb('GUIDE — LEVEL & RULES')}</b>\n` +
    `${TOP_DIV}\n` +
    `<i>doubling XP, titles aur reset timings</i>\n\n` +
    `📈 <b>${sc('doubling xp system')}</b>\n` +
    `<blockquote>Lv. 1 → <b>100 XP</b> · Lv. 2 → <b>200 XP</b> · Lv. 3 → <b>400 XP</b>\n` +
    `Lv. 4 → <b>800 XP</b> · Lv. 5 → <b>1,600 XP</b> <i>(har level 2x)</i></blockquote>\n\n` +
    `⭐ <b>${sc('xp kaise milta hai')}</b>\n` +
    `<blockquote>• Group message › <b>+10 XP</b> <i>(5 sec cooldown)</i>\n` +
    `• Daily /checkin › <b>+50 XP</b>\n` +
    `• Game play / loss › <b>+20 XP</b> · Game win › <b>+40 XP</b>\n` +
    `• Auction win › <b>+100 XP</b></blockquote>\n\n` +
    `👑 <b>${sc('profile title')}</b>\n` +
    `<blockquote>Default <b>None</b> — /store se title buy karte hi auto-update.</blockquote>\n\n` +
    `⏳ <b>${sc('auto-reset timings')}</b>\n` +
    `<blockquote>• Daily limits, /checkin & today msgs › <b>12:00 AM IST</b>\n` +
    `• Weekly msgs › <b>Monday 12:00 AM IST</b>\n` +
    `• Starting balance › <b>$0</b> <i>(live MongoDB data)</i></blockquote>\n` +
    `${MID_DIV}\n` +
    `<i>${sc('aniverse arena · page 4/4')}</i>`;
  return { text, keyboard };
}

bot.command('guide', async (ctx) => {
  const arg = (ctx.message.text.trim().split(/\s+/)[1] || '').toLowerCase();
  let startPage = 1;
  if (arg === '2' || arg === 'game' || arg === 'games') startPage = 2;
  if (arg === '3' || arg === 'card' || arg === 'cards' || arg === 'pvp') startPage = 3;
  if (arg === '4' || arg === 'level' || arg === 'xp' || arg === 'rules') startPage = 4;

  const { text, keyboard } = buildGuideView(startPage);
  const sent = await ctx.reply(text, {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
    reply_markup: keyboard.reply_markup,
  });
  trackBotMessage(sent);
});

bot.action('act_guide', async (ctx) => {
  touchCallbackMessage(ctx);
  await ctx.answerCbQuery();
  const { text, keyboard } = buildGuideView(1);
  const sent = await ctx.reply(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup });
  trackBotMessage(sent);
});

bot.action(/^gd_p_([1234])$/, async (ctx) => {
  const page = Number(ctx.match[1]);
  const { text, keyboard } = buildGuideView(page);
  await safeEdit(ctx, text, keyboard, `Guide · Page ${page}/4`);
});

// ==========================================
// 6. /dice [amount] — MULTIPLIER DICE (NO AUTO-DELETE)
// ==========================================
bot.command('dice', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return;
  const userId = String(ctx.from.id);
  const replyOpts = {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
  };

  if (activeLocks.has(`dice_${userId}`)) {
    return ctx.reply(`⏳ <i>${sc('wait')} — pehla roll khatam hone dein.</i>`, replyOpts);
  }

  const parts = ctx.message.text.trim().split(/\s+/);
  const amount = parseInt(parts[1], 10);
  if (!amount || amount < CONFIG.DICE_MIN_BET) {
    return ctx.reply(
      `● 🎲 <b>${sb('DICE BET')}</b>\n` +
        `${MID_DIV}\n` +
        `➤ <b>${sc('usage')}</b> › <code>/dice 1000</code>\n` +
        `➤ <b>${sc('min bet')}</b> › <code>$${fmt(CONFIG.DICE_MIN_BET)}</code> · <b>${sc('limit')}</b> › <code>${CONFIG.DICE_DAILY_LIMIT}/day</code>`,
      replyOpts
    );
  }

  const user = await getUser(ctx.from);
  if (user.daily.diceUsed >= CONFIG.DICE_DAILY_LIMIT) {
    return ctx.reply(
      `● 🚫 <b>${sb('LIMIT REACHED')}</b>\n` +
        `${MID_DIV}\n` +
        `➤ <b>${sc('rolls left')}</b> › <code>0/${CONFIG.DICE_DAILY_LIMIT}</code>\n` +
        `➤ <b>${sc('reset')}</b> › <code>${getTimeUntilMidnightIST()}</code> <i>(12:00 AM IST)</i>`,
      replyOpts
    );
  }

  const lockedUser = await User.findOneAndUpdate(
    {
      telegramId: userId,
      balance: { $gte: amount },
      'daily.diceUsed': { $lt: CONFIG.DICE_DAILY_LIMIT },
    },
    { $inc: { balance: -amount, 'daily.diceUsed': 1 } },
    { returnDocument: 'after' }
  );

  if (!lockedUser) {
    return ctx.reply(
      `● ❌ <b>${sb('LOW BALANCE')}</b>\n` +
        `${MID_DIV}\n` +
        `➤ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>`,
      replyOpts
    );
  }

  activeLocks.add(`dice_${userId}`);
  try {
    const diceMsg = await ctx.replyWithDice({
      reply_parameters: { message_id: ctx.message.message_id },
    });
    const rolled = diceMsg.dice.value;
    await sleep(3200);

    const payout = amount * rolled;
    const xpGain = rolled > 1 ? CONFIG.XP.GAME_WIN : CONFIG.XP.GAME_PLAY;
    const finalUser = await User.findOneAndUpdate(
      { telegramId: userId },
      { $inc: { balance: payout, wins: rolled > 1 ? 1 : 0, xp: xpGain } },
      { returnDocument: 'after' }
    );

    const left = CONFIG.DICE_DAILY_LIMIT - finalUser.daily.diceUsed;
    const lv = getLevelInfo(finalUser.xp);
    const statusLine =
      rolled === 1
        ? `😐 <b>1x · ${sc('same return')}</b> <i>(+${xpGain} XP)</i>`
        : `🔥 <b>${rolled}x · ${sc('win')}</b> <i>(+${xpGain} XP)</i>`;

    return ctx.reply(
      `● 🎲 <b>${sb('DICE')} · ${rolled}</b>\n` +
        `${MID_DIV}\n` +
        `${statusLine}\n` +
        `➤ <b>${sc('bet')}</b> › <code>$${fmt(amount)}</code> → <b>${sc('payout')}</b> › <code>$${fmt(payout)}</code>\n` +
        `➤ <b>${sc('balance')}</b> › <code>$${fmt(finalUser.balance)}</code> · Lv.${lv.level}\n` +
        `➤ <b>${sc('rolls left')}</b> › <code>${left}/${CONFIG.DICE_DAILY_LIMIT}</code>`,
      replyOpts
    );
  } finally {
    activeLocks.delete(`dice_${userId}`);
  }
});

// ==========================================
// 7. /jackpot — CINEMATIC 3-REEL ANIME SLOT (NO AUTO-DELETE)
// ==========================================
async function runJackpotSpin(ctx, replyToMsgId = null) {
  if (isAnonymousGroupActor(ctx)) return;
  const userId = String(ctx.from.id);
  const replyOpts = {
    parse_mode: 'HTML',
    ...(replyToMsgId ? { reply_parameters: { message_id: replyToMsgId } } : {}),
  };

  if (activeLocks.has(`jp_${userId}`)) {
    if (ctx.callbackQuery) {
      return ctx.answerCbQuery('⏳ Spin chal raha hai, thoda rukiyega!', { show_alert: true });
    }
    return ctx.reply(`⏳ <i>${sc('wait')} — pehla spin khatam hone dein.</i>`, replyOpts);
  }

  const existing = await getUser(ctx.from);
  const lockedUser = await User.findOneAndUpdate(
    { telegramId: userId, 'daily.jackpotUsed': { $lt: CONFIG.JACKPOT_DAILY_LIMIT } },
    { $inc: { 'daily.jackpotUsed': 1 } },
    { returnDocument: 'after' }
  );

  if (!lockedUser) {
    const resetIn = getTimeUntilMidnightIST();
    if (ctx.callbackQuery) {
      await ctx.answerCbQuery(`🚫 Limit reached! Reset in ${resetIn}`, { show_alert: true });
    }
    return ctx.reply(
      `● 🚫 <b>${sb('JACKPOT LIMIT REACHED')}</b>\n` +
        `${TOP_DIV}\n` +
        `<i>${esc(trimName(existing.name, 18))} — aaj ke saare spins khatam ho gaye.</i>\n` +
        `➤ <b>${sc('spins left')}</b> › <code>0/${CONFIG.JACKPOT_DAILY_LIMIT}</code>\n` +
        `➤ <b>${sc('balance')}</b> › <code>$${fmt(existing.balance)}</code>\n` +
        `${MID_DIV}\n` +
        `⏳ <b>${sc('next reset')}</b> › <code>${resetIn}</code> <i>(12:00 AM IST)</i>`,
      replyOpts
    );
  }

  if (ctx.callbackQuery) {
    await ctx.answerCbQuery('🎰 Jackpot spinning...').catch(() => {});
  }

  activeLocks.add(`jp_${userId}`);
  const len = JACKPOT_ICONS.length;
  const randIdx = () => Math.floor(Math.random() * len);
  const getIcon = (idx) => JACKPOT_ICONS[((idx % len) + len) % len];
  const spinNum = lockedUser.daily.jackpotUsed;
  const playerName = esc(trimName(lockedUser.name, 18));

  const renderSpinFrame = (reels, locked, statusText, pct) => {
    const top = reels.map((idx) => getIcon(idx - 1));
    const mid = reels.map((idx, i) => (locked[i] ? `【${getIcon(idx)}】` : ` ${getIcon(idx)} `));
    const botIcons = reels.map((idx) => getIcon(idx + 1));
    const lockLine = locked.map((l) => (l ? '🔒' : '↻')).join(' · ');

    return (
      `● 🎰 <b>${sb('ANIME JACKPOT')}</b>\n` +
      `${TOP_DIV}\n` +
      `<i>${playerName} · ${sc('spin')} #${spinNum}/${CONFIG.JACKPOT_DAILY_LIMIT}</i>\n` +
      `${MID_DIV}\n` +
      `▫   ${top[0]}   ·   ${top[1]}   ·   ${top[2]}   ▫\n` +
      `▸ ${mid[0]} ┃ ${mid[1]} ┃ ${mid[2]} ◂\n` +
      `▫   ${botIcons[0]}   ·   ${botIcons[1]}   ·   ${botIcons[2]}   ▫\n` +
      `${MID_DIV}\n` +
      `[ ${lockLine} ] <i>${statusText}</i>\n` +
      `${buildProgressBar(pct, 100, 10)}\n` +
      `<i>3/3 = $${fmt(CONFIG.JACKPOT_WIN_3)} · 2/3 = $${fmt(CONFIG.JACKPOT_WIN_2)}</i>`
    );
  };

  let msg = null;
  try {
    const r1 = randIdx();
    const r2 = randIdx();
    const r3 = randIdx();
    const isNearWin = r1 === r2;

    msg = await ctx.reply(
      renderSpinFrame([randIdx(), randIdx(), randIdx()], [false, false, false], sc('starting reels...'), 10),
      replyOpts
    );

    const safeSpinEdit = async (frameText) => {
      if (!msg) return;
      await ctx.telegram
        .editMessageText(msg.chat.id, msg.message_id, undefined, frameText, {
          parse_mode: 'HTML',
        })
        .catch(() => {});
    };

    await sleep(750);
    await safeSpinEdit(
      renderSpinFrame([randIdx(), randIdx(), randIdx()], [false, false, false], sc('spinning fast...'), 30)
    );

    await sleep(800);
    await safeSpinEdit(
      renderSpinFrame([r1, randIdx(), randIdx()], [true, false, false], `${sc('reel 1 locked')} · ${getIcon(r1)}`, 55)
    );

    await sleep(850);
    const frame3Status = isNearWin
      ? `⚡ ${sc('2/3 matched! slowing reel 3...')}`
      : `${sc('reel 2 locked')} · ${getIcon(r1)} ${getIcon(r2)}`;
    await safeSpinEdit(renderSpinFrame([r1, r2, randIdx()], [true, true, false], frame3Status, 80));

    if (isNearWin) {
      await sleep(800);
      await safeSpinEdit(
        renderSpinFrame([r1, r2, randIdx()], [true, true, false], `🔥 ${sc('mega jackpot tension...')}`, 92)
      );
      await sleep(900);
    } else {
      await sleep(850);
    }

    let reward = 0;
    let resultHeader = `💀 <b>${sb('NO MATCH')}</b>`;
    let banner =
      `<blockquote>💀 <b>${sc('all icons different')}</b>\n` +
      `<i>Better luck on the next spin!</i></blockquote>`;

    if (r1 === r2 && r2 === r3) {
      reward = CONFIG.JACKPOT_WIN_3;
      resultHeader = `🏆 <b>${sb('MEGA JACKPOT')}</b>`;
      banner =
        `<blockquote>🎆 <b>3/3 · ${sc('all icons matched')}!</b>\n` +
        `🔥 <b>${sc('mega prize')} › +$${fmt(reward)}</b></blockquote>`;
    } else if (r1 === r2 || r2 === r3 || r1 === r3) {
      reward = CONFIG.JACKPOT_WIN_2;
      resultHeader = `✨ <b>${sb('DOUBLE MATCH')}</b>`;
      banner =
        `<blockquote>✨ <b>2/3 · ${sc('icons matched')}!</b>\n` +
        `💵 <b>${sc('win prize')} › +$${fmt(reward)}</b></blockquote>`;
    }

    const xpGain = reward > 0 ? CONFIG.XP.GAME_WIN : CONFIG.XP.GAME_PLAY;
    const finalUser = await User.findOneAndUpdate(
      { telegramId: userId },
      { $inc: { balance: reward, wins: reward > 0 ? 1 : 0, losses: reward === 0 ? 1 : 0, xp: xpGain } },
      { returnDocument: 'after' }
    );

    const beforeLv = getLevelInfo(finalUser.xp - xpGain);
    const lv = getLevelInfo(finalUser.xp);
    const left = CONFIG.JACKPOT_DAILY_LIMIT - finalUser.daily.jackpotUsed;
    const levelUpLine =
      lv.level > beforeLv.level
        ? `\n🎉 <b>${sc('level up')}</b> › Lv. ${beforeLv.level} → <b>Lv. ${lv.level}</b>`
        : '';

    const finalText =
      `● ${resultHeader}\n` +
      `${TOP_DIV}\n` +
      `<i>${playerName} · ${sc('spin')} #${spinNum}/${CONFIG.JACKPOT_DAILY_LIMIT}</i>\n` +
      `${MID_DIV}\n` +
      `▫   ${getIcon(r1 - 1)}   ·   ${getIcon(r2 - 1)}   ·   ${getIcon(r3 - 1)}   ▫\n` +
      `▸ 【${getIcon(r1)}】 ┃ 【${getIcon(r2)}】 ┃ 【${getIcon(r3)}】 ◂\n` +
      `▫   ${getIcon(r1 + 1)}   ·   ${getIcon(r2 + 1)}   ·   ${getIcon(r3 + 1)}   ▫\n` +
      `${MID_DIV}\n` +
      `${banner}\n` +
      `➤ <b>${sc('prize')}</b> › <code>+$${fmt(reward)}</code>  |  <b>${sc('bonus')}</b> › <code>+${xpGain} XP</code>\n` +
      `➤ <b>${sc('balance')}</b> › <code>$${fmt(finalUser.balance)}</code> · Lv.${lv.level}${levelUpLine}\n` +
      `➤ <b>${sc('spins left')}</b> › <code>${left}/${CONFIG.JACKPOT_DAILY_LIMIT}</code>\n` +
      `${MID_DIV}\n` +
      `<i>${sc('aniverse arena')} · ${getTimestampIST()}</i>`;

    const kbRows = [];
    if (left > 0) {
      kbRows.push([Markup.button.callback(`✦ 🎰 ${sc('spin again')} (${left}) ✦`, `jp_again_${userId}`)]);
    }
    kbRows.push([
      Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
      Markup.button.callback(`✦ 🏆 ${sc('top')} ✦`, 'act_lb'),
    ]);
    const finalKb = Markup.inlineKeyboard(kbRows);

    try {
      await ctx.telegram.editMessageText(msg.chat.id, msg.message_id, undefined, finalText, {
        parse_mode: 'HTML',
        reply_markup: finalKb.reply_markup,
      });
    } catch (_) {
      await ctx.reply(finalText, {
        parse_mode: 'HTML',
        reply_markup: finalKb.reply_markup,
      });
    }
  } catch (err) {
    if (!msg) {
      await User.updateOne({ telegramId: userId }, { $inc: { 'daily.jackpotUsed': -1 } }).catch(() => {});
    }
    console.error('Jackpot Error:', err.message);
  } finally {
    activeLocks.delete(`jp_${userId}`);
  }
}

bot.command('jackpot', (ctx) => runJackpotSpin(ctx, ctx.message.message_id));

bot.action(/^jp_again_(\d+)$/, (ctx) => {
  if (String(ctx.from.id) !== ctx.match[1]) {
    return ctx.answerCbQuery('Apna khud ka /jackpot start karein!', { show_alert: true });
  }
  return runJackpotSpin(ctx, null);
});

// ==========================================
// 8. /attack — 5-ROUND DICE DUEL + TIE OVERTIME (NO AUTO-DELETE)
// ==========================================
function buildAttackUsageText(user, errorMsg = '') {
  const today = getTodayIST();
  const used = user.daily?.date === today ? (user.daily.attackUsed || 0) : 0;
  const left = Math.max(0, CONFIG.ATTACK_DAILY_LIMIT - used);
  const errLine = errorMsg ? `⚠️ <i>${esc(errorMsg)}</i>\n` : '';

  return (
    `『 ⚔️ <b>${sb('ARENA DUEL')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `${errLine}` +
    `▸ <b>${sc('syntax')}</b> › <code>/attack @user</code> <i>(ya reply)</i>\n` +
    `▸ <b>${sc('with bet')}</b> › <code>/attack @user ${CONFIG.ATTACK_MIN_BAL}</code>\n` +
    `${MID_DIV}\n` +
    `▸ <b>${sc('min bal')}</b> › <code>$${fmt(CONFIG.ATTACK_MIN_BAL)}</code> · <b>${sc('limit')}</b> › <code>${CONFIG.ATTACK_DAILY_LIMIT}/day</code>\n` +
    `▸ <b>${sc('victory')}</b> › <b>+25%</b> of rival's balance\n` +
    `▸ <b>${sc('reject')}</b> › <b>-5%</b> if declined <i>(→ Vault)</i>\n` +
    `${MID_DIV}\n` +
    `▸ <b>${sc('left today')}</b> › <code>${left}/${CONFIG.ATTACK_DAILY_LIMIT}</code> · <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>`
  );
}

function buildAttackChallengeCard(duel, leftToday) {
  const p1Name = esc(trimName(duel.p1Name, 14));
  const p2Name = esc(trimName(duel.p2Name, 14));
  const p1Handle = duel.p1Username ? `<code>@${esc(duel.p1Username)}</code> · ` : '';
  const p2Handle = duel.p2Username ? `<code>@${esc(duel.p2Username)}</code> · ` : '';

  return (
    `『 ⚔️ <b>${sb('DUEL SUMMONS')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `<blockquote>⚡ <b>${p1Name}</b> · <i>Lv.${duel.p1Level} ${esc(duel.p1Title)}</i>\n` +
    `   ↳ ${p1Handle}Stake <code>$${fmt(duel.p1Preview)}</code>\n` +
    `\n` +
    `⬦ ───── ⚔ ───── ⬦\n` +
    `\n` +
    `🔥 <b>${p2Name}</b> · <i>Lv.${duel.p2Level} ${esc(duel.p2Title)}</i>\n` +
    `   ↳ ${p2Handle}Stake <code>$${fmt(duel.p2Preview)}</code></blockquote>\n` +
    `${MID_DIV}\n` +
    `▸ <b>${sc('format')}</b> › 5-Round Dice <i>(Tie → Overtime)</i>\n` +
    `▸ <b>${sc('victory')}</b> › <b>+25%</b> of rival's balance\n` +
    `▸ <b>${sc('reject')}</b> › <b>-5%</b> if declined <i>(→ Vault · 0 limit)</i>\n` +
    `▸ <b>${sc('expires')}</b> › <code>5m</code> · <i>${sc('left')}: ${leftToday}/${CONFIG.ATTACK_DAILY_LIMIT}</i>\n` +
    `${MID_DIV}\n` +
    `<i>${p2Name} — ACCEPT ya REJECT chunein:</i>`
  );
}

function buildAttackBoard(duel) {
  const isTieBreaker = duel.round > 5;
  const p1Short = esc(trimName(duel.p1Name, 11));
  const p2Short = esc(trimName(duel.p2Name, 11));
  const totalPot = (duel.p1Stake || 0) + (duel.p2Stake || 0);

  const titleText = isTieBreaker
    ? `『 ⚡ <b>${sb(`OVERTIME · ROUND ${duel.round}`)}</b> 』`
    : `『 ⚔️ <b>${sb(`ARENA · ROUND ${duel.round}/5`)}</b> 』`;

  const doneCount = Math.min(5, duel.history.length);
  const pips = isTieBreaker
    ? `⚡ <i>${sc('tie — continuing until winner')}</i>`
    : `${'■ '.repeat(doneCount)}${'□ '.repeat(5 - doneCount)}`.trim();

  const histLines = [...duel.history];
  if (duel.turn === 2 && duel.p1Roll !== null) {
    histLines.push(`<code>R${duel.round}</code> · <b>${duel.p1Roll}</b> ▸ … · <i>${p2Short} rolling</i>`);
  }
  const visibleLogs = histLines.slice(-8);
  const logBlock = visibleLogs.length
    ? `<blockquote>${visibleLogs.join('\n')}</blockquote>\n`
    : `<blockquote><i>${sc('waiting for first dice roll…')}</i></blockquote>\n`;

  const turnName = duel.turn === 1 ? p1Short : p2Short;

  return (
    `${titleText}\n` +
    `${TOP_DIV}\n` +
    `<b>${p1Short}</b>  <code>[ ${duel.p1Score} ]</code>  ━━  <code>[ ${duel.p2Score} ]</code>  <b>${p2Short}</b>\n` +
    `▸ <b>${sc('rounds')}</b> › ${pips}\n` +
    `${logBlock}` +
    `${MID_DIV}\n` +
    `▸ <b>${sc('pot')}</b> › <code>$${fmt(totalPot)}</code> <i>(25% each)</i>\n` +
    `▸ <b>${sc('turn')}</b> › <b>${turnName}</b> — button dabakar dice roll karein!`
  );
}

bot.command('attack', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return;
  const p1Id = String(ctx.from.id);
  const replyOpts = {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
  };

  if (activeLocks.has(`atk_cmd_${p1Id}`)) {
    return ctx.reply(`⏳ <i>${sc('wait')} — pehla challenge bhej rahe hain.</i>`, replyOpts);
  }

  activeLocks.add(`atk_cmd_${p1Id}`);
  try {
    await cleanupExpiredDuels();
    const p1 = await getUser(ctx.from);
    const parts = ctx.message.text.trim().split(/\s+/);

    let targetUser = null;
    let rawAmount;

    if (ctx.message.reply_to_message?.from) {
      if (ctx.message.reply_to_message.from.is_bot || String(ctx.message.reply_to_message.from.id) === ANON_GROUP_ID) {
        return ctx.reply(buildAttackUsageText(p1, 'Is target par attack nahi kar sakte.'), replyOpts);
      }
      targetUser = await getUser(ctx.message.reply_to_message.from);
      rawAmount = parts[1];
    } else if (parts[1] && parts[1].startsWith('@')) {
      const uname = parts[1].slice(1).toLowerCase();
      targetUser = await User.findOne({ username: uname, ...EXCLUDED_USER_FILTER });
      if (!targetUser) {
        return ctx.reply(
          buildAttackUsageText(p1, 'Ye user bot me registered nahi hai. Unke msg par reply karein.'),
          replyOpts
        );
      }
      rawAmount = parts[2];
    } else {
      return ctx.reply(buildAttackUsageText(p1), replyOpts);
    }

    if (targetUser.telegramId === p1.telegramId) {
      return ctx.reply(buildAttackUsageText(p1, 'Khud par attack nahi kar sakte.'), replyOpts);
    }

    let requestedBet = CONFIG.ATTACK_MIN_BAL;
    if (rawAmount !== undefined) {
      if (!/^\d+$/.test(rawAmount)) {
        return ctx.reply(buildAttackUsageText(p1, `Sahi amount likhein (min $${fmt(CONFIG.ATTACK_MIN_BAL)}).`), replyOpts);
      }
      const parsed = Number(rawAmount);
      if (!Number.isSafeInteger(parsed) || parsed < CONFIG.ATTACK_MIN_BAL) {
        return ctx.reply(
          buildAttackUsageText(p1, `Minimum attack bet $${fmt(CONFIG.ATTACK_MIN_BAL)} hai.`),
          replyOpts
        );
      }
      requestedBet = parsed;
    }

    if (findUserActiveDuel(p1.telegramId)) {
      return ctx.reply(
        `『 ⏳ <b>${sb('BUSY IN DUEL')}</b> 』\n` +
          `${MID_DIV}\n` +
          `<i>Aap pehle se ek battle me hain. Uske khatam hone ka wait karein!</i>`,
        replyOpts
      );
    }
    if (findUserActiveDuel(targetUser.telegramId)) {
      return ctx.reply(
        `『 ⏳ <b>${sb('RIVAL BUSY')}</b> 』\n` +
          `${MID_DIV}\n` +
          `<i>${esc(trimName(targetUser.name, 16))} abhi kisi aur duel me busy hain!</i>`,
        replyOpts
      );
    }

    if (p1.balance < requestedBet) {
      return ctx.reply(
        `『 ❌ <b>${sb('LOW BALANCE')}</b> 』\n` +
          `${MID_DIV}\n` +
          `▸ <b>${sc('required')}</b> › <code>$${fmt(requestedBet)}</code>\n` +
          `▸ <b>${sc('balance')}</b> › <code>$${fmt(p1.balance)}</code>`,
        replyOpts
      );
    }
    if (targetUser.balance < requestedBet) {
      return ctx.reply(
        `『 ❌ <b>${sb('RIVAL LOW BALANCE')}</b> 』\n` +
          `${MID_DIV}\n` +
          `<i>${esc(trimName(targetUser.name, 16))} ke paas minimum <code>$${fmt(requestedBet)}</code> nahi hain.</i>`,
        replyOpts
      );
    }

    const today = getTodayIST();
    const usedToday = p1.daily?.date === today ? (p1.daily.attackUsed || 0) : 0;
    if (usedToday >= CONFIG.ATTACK_DAILY_LIMIT) {
      return ctx.reply(
        `『 🚫 <b>${sb('LIMIT REACHED')}</b> 』\n` +
          `${MID_DIV}\n` +
          `▸ <b>${sc('left today')}</b> › <code>0/${CONFIG.ATTACK_DAILY_LIMIT}</code>\n` +
          `▸ <b>${sc('reset')}</b> › <code>${getTimeUntilMidnightIST()}</code> <i>(12:00 AM IST)</i>`,
        replyOpts
      );
    }

    const p1Lv = getLevelInfo(p1.xp);
    const p2Lv = getLevelInfo(targetUser.xp);
    const duelId = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`;

    const duel = {
      id: duelId,
      status: 'pending',
      createdAt: Date.now(),
      createdDate: today,
      lastActionAt: Date.now(),
      chatId: ctx.chat.id,
      msgId: null,
      p1Id: p1.telegramId,
      p1Name: p1.name,
      p1Username: p1.username || '',
      p1Level: p1Lv.level,
      p1Title: getDisplayTitle(p1),
      p1Preview: Math.floor(p1.balance * CONFIG.ATTACK_STEAL_PERCENT),
      p2Id: targetUser.telegramId,
      p2Name: targetUser.name,
      p2Username: targetUser.username || '',
      p2Level: p2Lv.level,
      p2Title: getDisplayTitle(targetUser),
      p2Preview: Math.floor(targetUser.balance * CONFIG.ATTACK_STEAL_PERCENT),
      minBalRequired: requestedBet,
      p1Stake: 0,
      p2Stake: 0,
      round: 1,
      turn: 1,
      p1Score: 0,
      p2Score: 0,
      p1Roll: null,
      history: [],
      rolling: false,
    };

    const leftToday = Math.max(0, CONFIG.ATTACK_DAILY_LIMIT - usedToday);
    const kb = Markup.inlineKeyboard([
      [
        Markup.button.callback(`✦ ⚔️ ${sc('accept')} ✦`, `atk_acc_${duelId}`),
        Markup.button.callback(`✦ 🏳️ ${sc('reject')} · -5% ✦`, `atk_dec_${duelId}`),
      ],
    ]);

    activeAttacks.set(duelId, duel);
    try {
      const sent = await ctx.reply(buildAttackChallengeCard(duel, leftToday), {
        ...replyOpts,
        reply_markup: kb.reply_markup,
      });
      duel.msgId = sent.message_id;
    } catch (sendErr) {
      activeAttacks.delete(duelId);
      throw sendErr;
    }
  } finally {
    activeLocks.delete(`atk_cmd_${p1Id}`);
  }
});

bot.action(/^atk_dec_([a-z0-9]+)$/, async (ctx) => {
  await cleanupExpiredDuels();
  const duel = activeAttacks.get(ctx.match[1]);
  if (!duel || duel.status !== 'pending') {
    return ctx.answerCbQuery('Duel expire ya khatam ho chuka hai.', { show_alert: true });
  }
  if (String(ctx.from.id) !== duel.p2Id) {
    return ctx.answerCbQuery(
      `Sirf ${trimName(duel.p2Name, 14)} hi reject kar sakte hain!`,
      { show_alert: true }
    );
  }

  duel.status = 'rejecting';
  activeAttacks.delete(duel.id);

  try {
    let penalty = 0;
    let updatedDefender = null;

    for (let attempt = 0; attempt < 2; attempt++) {
      const freshDef = await User.findOne({ telegramId: duel.p2Id });
      if (!freshDef) break;
      const calcPenalty = Math.floor(Math.max(0, freshDef.balance) * CONFIG.ATTACK_REJECT_PENALTY);
      if (calcPenalty <= 0) {
        penalty = 0;
        updatedDefender = freshDef;
        break;
      }
      const res = await User.findOneAndUpdate(
        { telegramId: duel.p2Id, balance: { $gte: calcPenalty } },
        { $inc: { balance: -calcPenalty } },
        { returnDocument: 'after' }
      );
      if (res) {
        penalty = calcPenalty;
        updatedDefender = res;
        break;
      }
    }

    if (penalty > 0) {
      await GlobalState.updateOne({ _id: 'main' }, { $inc: { vault: penalty } }, { upsert: true });
    }

    await ctx.answerCbQuery(
      penalty > 0 ? `🏳️ Rejected! -$${fmt(penalty)} (5% penalty)` : '🏳️ Duel rejected!',
      { show_alert: true }
    );

    const text =
      `『 🏳️ <b>${sb('DUEL REJECTED')}</b> 』\n` +
      `${TOP_DIV}\n` +
      `<i>${esc(trimName(duel.p2Name, 16))} ne duel reject kiya — limit count nahi laga.</i>\n` +
      `▸ <b>${sc('penalty')}</b> › <code>-$${fmt(penalty)}</code> <i>(5% → Vault)</i>\n` +
      `▸ <b>${sc('balance')}</b> › <code>$${fmt(updatedDefender?.balance || 0)}</code>`;

    return ctx.editMessageText(text, { parse_mode: 'HTML' }).catch(() => {});
  } catch (err) {
    console.error('Attack Reject Error:', err.message);
  }
});

bot.action(/^atk_acc_([a-z0-9]+)$/, async (ctx) => {
  await cleanupExpiredDuels();
  const duel = activeAttacks.get(ctx.match[1]);
  if (!duel || duel.status !== 'pending') {
    return ctx.answerCbQuery('Duel expire ya khatam ho chuka hai.', { show_alert: true });
  }
  if (String(ctx.from.id) !== duel.p2Id) {
    return ctx.answerCbQuery(
      `Sirf ${trimName(duel.p2Name, 14)} hi duel accept kar sakte hain!`,
      { show_alert: true }
    );
  }

  duel.status = 'locking';
  try {
    const [p1Fresh, p2Fresh] = await Promise.all([
      User.findOne({ telegramId: duel.p1Id }),
      User.findOne({ telegramId: duel.p2Id }),
    ]);

    if (!p1Fresh || !p2Fresh) {
      activeAttacks.delete(duel.id);
      return ctx.editMessageText(`『 ❌ <b>${sb('DUEL CANCELLED')}</b> 』`, { parse_mode: 'HTML' }).catch(() => {});
    }

    if (p1Fresh.balance < duel.minBalRequired || p2Fresh.balance < duel.minBalRequired) {
      activeAttacks.delete(duel.id);
      await ctx.answerCbQuery(`Balance $${fmt(duel.minBalRequired)} se kam ho gaya!`, { show_alert: true });
      return ctx.editMessageText(
        `『 ❌ <b>${sb('DUEL CANCELLED')}</b> 』\n${MID_DIV}\n<i>Minimum <code>$${fmt(duel.minBalRequired)}</code> balance requirement poori nahi hui.</i>`,
        { parse_mode: 'HTML' }
      ).catch(() => {});
    }

    const today = getTodayIST();
    if (p1Fresh.daily?.date !== today) {
      await User.updateOne(
        { telegramId: duel.p1Id },
        {
          $set: {
            'daily.date': today,
            'daily.checkedIn': false,
            'daily.diceUsed': 0,
            'daily.jackpotUsed': 0,
            'daily.quizUsed': 0,
            'daily.attackUsed': 0,
            'daily.msgs': 0,
          },
        }
      );
    }

    const countedP1 = await User.findOneAndUpdate(
      {
        telegramId: duel.p1Id,
        $or: [
          { 'daily.attackUsed': { $exists: false } },
          { 'daily.attackUsed': { $lt: CONFIG.ATTACK_DAILY_LIMIT } },
        ],
      },
      { $set: { 'daily.date': today }, $inc: { 'daily.attackUsed': 1 } },
      { returnDocument: 'after' }
    );

    if (!countedP1) {
      activeAttacks.delete(duel.id);
      await ctx.answerCbQuery('Challenger ki daily attack limit poori ho gayi!', { show_alert: true });
      return ctx.editMessageText(
        `『 🚫 <b>${sb('LIMIT REACHED')}</b> 』\n${MID_DIV}\n<i>Challenger aaj ke ${CONFIG.ATTACK_DAILY_LIMIT} attacks poore kar chuka hai.</i>`,
        { parse_mode: 'HTML' }
      ).catch(() => {});
    }

    const p1Stake = Math.floor(p1Fresh.balance * CONFIG.ATTACK_STEAL_PERCENT);
    const p2Stake = Math.floor(p2Fresh.balance * CONFIG.ATTACK_STEAL_PERCENT);

    const p1Locked = await User.findOneAndUpdate(
      { telegramId: duel.p1Id, balance: { $gte: p1Stake } },
      { $inc: { balance: -p1Stake } },
      { returnDocument: 'after' }
    );
    if (!p1Locked) {
      await User.updateOne(
        { telegramId: duel.p1Id, 'daily.attackUsed': { $gt: 0 } },
        { $inc: { 'daily.attackUsed': -1 } }
      ).catch(() => {});
      activeAttacks.delete(duel.id);
      return ctx.editMessageText(
        `『 ❌ <b>${sb('DUEL CANCELLED')}</b> 』\n${MID_DIV}\n<i>Challenger ka balance kam pad gaya!</i>`,
        { parse_mode: 'HTML' }
      ).catch(() => {});
    }

    const p2Locked = await User.findOneAndUpdate(
      { telegramId: duel.p2Id, balance: { $gte: p2Stake } },
      { $inc: { balance: -p2Stake } },
      { returnDocument: 'after' }
    );
    if (!p2Locked) {
      await Promise.all([
        User.updateOne({ telegramId: duel.p1Id }, { $inc: { balance: p1Stake } }),
        User.updateOne(
          { telegramId: duel.p1Id, 'daily.attackUsed': { $gt: 0 } },
          { $inc: { 'daily.attackUsed': -1 } }
        ).catch(() => {}),
      ]);
      activeAttacks.delete(duel.id);
      return ctx.editMessageText(
        `『 ❌ <b>${sb('DUEL CANCELLED')}</b> 』\n${MID_DIV}\n<i>Rival ka balance kam pad gaya!</i>`,
        { parse_mode: 'HTML' }
      ).catch(() => {});
    }

    duel.p1Name = p1Locked.name;
    duel.p2Name = p2Locked.name;
    duel.p1Stake = p1Stake;
    duel.p2Stake = p2Stake;
    duel.status = 'playing';
    duel.lastActionAt = Date.now();

    await ctx.answerCbQuery('⚔️ Duel Accepted — Round 1 Started!');
    const kb = Markup.inlineKeyboard([
      [Markup.button.callback(`✦ 🎲 ${sc('roll')} · ${trimName(duel.p1Name, 12)} ✦`, `atk_roll_${duel.id}`)],
    ]);
    return ctx.editMessageText(buildAttackBoard(duel), {
      parse_mode: 'HTML',
      reply_markup: kb.reply_markup,
    });
  } catch (err) {
    if (duel.status === 'locking') duel.status = 'pending';
    console.error('Attack Accept Error:', err.message);
  }
});

bot.action(/^atk_roll_([a-z0-9]+)$/, async (ctx) => {
  const duel = activeAttacks.get(ctx.match[1]);
  if (!duel || duel.status !== 'playing') {
    return ctx.answerCbQuery('Duel khatam ho chuka hai.', { show_alert: true });
  }
  if (duel.rolling) {
    return ctx.answerCbQuery('⏳ Dice roll ho raha hai, wait karein...');
  }

  const expectedId = duel.turn === 1 ? duel.p1Id : duel.p2Id;
  if (String(ctx.from.id) !== expectedId) {
    return ctx.answerCbQuery('Abhi aapki turn nahi hai!', { show_alert: true });
  }

  duel.rolling = true;
  duel.lastActionAt = Date.now();
  await ctx.answerCbQuery('🎲 Dice rolling...').catch(() => {});

  try {
    const diceOpts = ctx.callbackQuery?.message?.message_id
      ? { reply_parameters: { message_id: ctx.callbackQuery.message.message_id } }
      : {};
    const diceMsg = await ctx.replyWithDice(diceOpts);
    const val = diceMsg.dice.value;
    await sleep(3000);

    duel.lastActionAt = Date.now();

    if (duel.turn === 1) {
      duel.p1Roll = val;
      duel.turn = 2;
      duel.rolling = false;

      const kb = Markup.inlineKeyboard([
        [Markup.button.callback(`✦ 🎲 ${sc('roll')} · ${trimName(duel.p2Name, 12)} ✦`, `atk_roll_${duel.id}`)],
      ]);
      return ctx.editMessageText(buildAttackBoard(duel), {
        parse_mode: 'HTML',
        reply_markup: kb.reply_markup,
      }).catch(async () => {
        const sent = await ctx.reply(buildAttackBoard(duel), {
          parse_mode: 'HTML',
          reply_markup: kb.reply_markup,
        });
        duel.msgId = sent.message_id;
      });
    }

    const p1Val = duel.p1Roll;
    const p2Val = val;
    let winLabel = `<i>${sc('tie')}</i>`;
    if (p1Val > p2Val) {
      duel.p1Score += 1;
      winLabel = `<b>${esc(trimName(duel.p1Name, 10))}</b>`;
    } else if (p2Val > p1Val) {
      duel.p2Score += 1;
      winLabel = `<b>${esc(trimName(duel.p2Name, 10))}</b>`;
    }
    duel.history.push(`<code>R${duel.round}</code> · ${p1Val} ▸ ${p2Val} · ${winLabel}`);
    duel.p1Roll = null;

    if (duel.round >= 5 && duel.p1Score !== duel.p2Score) {
      duel.status = 'finishing';
      activeAttacks.delete(duel.id);

      const p1Won = duel.p1Score > duel.p2Score;
      const winnerId = p1Won ? duel.p1Id : duel.p2Id;
      const loserId = p1Won ? duel.p2Id : duel.p1Id;
      const winnerName = p1Won ? duel.p1Name : duel.p2Name;
      const loserName = p1Won ? duel.p2Name : duel.p1Name;
      const winScore = p1Won ? duel.p1Score : duel.p2Score;
      const loseScore = p1Won ? duel.p2Score : duel.p1Score;
      const winnerRefund = p1Won ? duel.p1Stake : duel.p2Stake;
      const stolenAmount = p1Won ? duel.p2Stake : duel.p1Stake;

      const [winnerUser, loserUser] = await Promise.all([
        User.findOneAndUpdate(
          { telegramId: winnerId },
          {
            $inc: {
              balance: winnerRefund + stolenAmount,
              wins: 1,
              attackWins: 1,
              xp: CONFIG.XP.GAME_WIN,
            },
          },
          { returnDocument: 'after' }
        ),
        User.findOneAndUpdate(
          { telegramId: loserId },
          { $inc: { losses: 1, attackLosses: 1, xp: CONFIG.XP.GAME_PLAY } },
          { returnDocument: 'after' }
        ),
      ]);

      const wBefore = getLevelInfo(winnerUser.xp - CONFIG.XP.GAME_WIN);
      const wLv = getLevelInfo(winnerUser.xp);
      const lLv = getLevelInfo(loserUser.xp);
      const wLvlUp = wLv.level > wBefore.level ? ` <i>(Lv Up!)</i>` : '';
      const visibleHistory = duel.history.slice(-8);

      const finalMsg =
        `『 🏆 <b>${sb('CLASH VICTORY')}</b> 』\n` +
        `${TOP_DIV}\n` +
        `<blockquote>👑 <b>${esc(trimName(winnerName, 14))}</b> <i>defeated</i> <b>${esc(trimName(loserName, 14))}</b>\n` +
        `▸ <b>${sc('score')}</b> › <code>${winScore} – ${loseScore}</code>\n` +
        `▸ <b>${sc('stolen')}</b> › <code>+$${fmt(stolenAmount)}</code> <i>(25%)</i>\n` +
        `▸ <b>${sc('reward')}</b> › <code>+${CONFIG.XP.GAME_WIN} XP</code>${wLvlUp}</blockquote>\n` +
        `${MID_DIV}\n` +
        `${visibleHistory.join('\n')}\n` +
        `${MID_DIV}\n` +
        `▸ <b>${esc(trimName(winnerName, 12))}</b> › <code>$${fmt(winnerUser.balance)}</code> · Lv.${wLv.level}\n` +
        `▸ <b>${esc(trimName(loserName, 12))}</b> › <code>$${fmt(loserUser.balance)}</code> · Lv.${lLv.level}`;

      const finalKb = Markup.inlineKeyboard([
        [
          Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
          Markup.button.callback(`✦ 🏆 ${sc('top')} ✦`, 'act_lb'),
        ],
      ]);

      return ctx.editMessageText(finalMsg, {
        parse_mode: 'HTML',
        reply_markup: finalKb.reply_markup,
      }).catch(() =>
        ctx.reply(finalMsg, {
          parse_mode: 'HTML',
          reply_markup: finalKb.reply_markup,
        })
      );
    }

    duel.round += 1;
    duel.turn = 1;
    duel.rolling = false;

    const kb = Markup.inlineKeyboard([
      [Markup.button.callback(`✦ 🎲 ${sc('roll')} · ${trimName(duel.p1Name, 12)} ✦`, `atk_roll_${duel.id}`)],
    ]);
    return ctx.editMessageText(buildAttackBoard(duel), {
      parse_mode: 'HTML',
      reply_markup: kb.reply_markup,
    }).catch(async () => {
      const sent = await ctx.reply(buildAttackBoard(duel), {
        parse_mode: 'HTML',
        reply_markup: kb.reply_markup,
      });
      duel.msgId = sent.message_id;
    });
  } catch (err) {
    if (duel.status === 'playing') duel.rolling = false;
    console.error('Attack Roll Error:', err.message);
  }
});

// ==========================================
// 9. /quiz [easy|medium|hard] [amount] (NO AUTO-DELETE)
// ==========================================
const QUIZ_MODE_ICON = { easy: '🟢', medium: '🟡', hard: '🔴' };

function buildQuizSyntaxText(user, errorMsg = '') {
  const left = Math.max(0, CONFIG.QUIZ_DAILY_LIMIT - (user.daily?.quizUsed || 0));
  const qm = CONFIG.QUIZ_MULTIPLIERS;
  const errLine = errorMsg ? `⚠️ <i>${esc(errorMsg)}</i>\n` : '';

  return (
    `● 🧠 <b>${sb('QUIZ BET')}</b>\n` +
    `${TOP_DIV}\n` +
    `${errLine}` +
    `➤ <b>${sc('syntax')}</b> › <code>/quiz [mode] [amount]</code>\n` +
    `➤ <b>${sc('example')}</b> › <code>/quiz easy 1000</code>\n` +
    `${MID_DIV}\n` +
    `🟢 <b>${sc('easy')}</b> › <b>${qm.easy}x</b>  ·  🟡 <b>${sc('med')}</b> › <b>${qm.medium}x</b>  ·  🔴 <b>${sc('hard')}</b> › <b>${qm.hard}x</b>\n` +
    `${MID_DIV}\n` +
    `➤ <b>${sc('min bet')}</b> › <code>$${fmt(CONFIG.QUIZ_MIN_BET)}</code> · <b>${sc('limit')}</b> › <code>${CONFIG.QUIZ_DAILY_LIMIT}/day</code>\n` +
    `➤ <b>${sc('left today')}</b> › <code>${left}/${CONFIG.QUIZ_DAILY_LIMIT}</code> · <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>`
  );
}

bot.command('quiz', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return;
  const userId = String(ctx.from.id);
  const replyOpts = {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
  };

  if (activeLocks.has(`quiz_${userId}`)) {
    return ctx.reply(`⏳ <i>${sc('wait')} — aapka quiz start ho raha hai.</i>`, replyOpts);
  }

  const user = await getUser(ctx.from);
  const parts = ctx.message.text.trim().split(/\s+/);

  if (parts.length < 2) {
    return ctx.reply(buildQuizSyntaxText(user), replyOpts);
  }

  const mode = (parts[1] || '').toLowerCase();
  const rawAmount = parts[2] || '';

  if (parts.length !== 3 || !QUIZ_MODE_ICON[mode] || !/^\d+$/.test(rawAmount)) {
    return ctx.reply(
      buildQuizSyntaxText(user, 'Invalid syntax — sahi format follow karein.'),
      replyOpts
    );
  }

  const amount = Number(rawAmount);
  if (!Number.isSafeInteger(amount) || amount < CONFIG.QUIZ_MIN_BET) {
    return ctx.reply(
      buildQuizSyntaxText(user, `Minimum bet $${fmt(CONFIG.QUIZ_MIN_BET)} honi chahiye.`),
      replyOpts
    );
  }

  if (user.daily.quizUsed >= CONFIG.QUIZ_DAILY_LIMIT) {
    return ctx.reply(
      `● 🚫 <b>${sb('QUIZ LIMIT REACHED')}</b>\n` +
        `${MID_DIV}\n` +
        `➤ <b>${sc('left today')}</b> › <code>0/${CONFIG.QUIZ_DAILY_LIMIT}</code>\n` +
        `➤ <b>${sc('reset')}</b> › <code>${getTimeUntilMidnightIST()}</code> <i>(12:00 AM IST)</i>`,
      replyOpts
    );
  }

  activeLocks.add(`quiz_${userId}`);
  try {
    const locked = await User.findOneAndUpdate(
      {
        telegramId: userId,
        balance: { $gte: amount },
        'daily.quizUsed': { $lt: CONFIG.QUIZ_DAILY_LIMIT },
      },
      { $inc: { balance: -amount, 'daily.quizUsed': 1 } },
      { returnDocument: 'after' }
    );

    if (!locked) {
      const latest = await User.findOne({ telegramId: userId });
      if (latest && latest.daily.quizUsed >= CONFIG.QUIZ_DAILY_LIMIT) {
        return ctx.reply(
          `● 🚫 <b>${sb('QUIZ LIMIT REACHED')}</b>\n` +
            `${MID_DIV}\n` +
            `➤ <b>${sc('left today')}</b> › <code>0/${CONFIG.QUIZ_DAILY_LIMIT}</code>\n` +
            `➤ <b>${sc('reset')}</b> › <code>${getTimeUntilMidnightIST()}</code> <i>(12:00 AM IST)</i>`,
          replyOpts
        );
      }
      return ctx.reply(
        `● ❌ <b>${sb('LOW BALANCE')}</b>\n` +
          `${MID_DIV}\n` +
          `➤ <b>${sc('balance')}</b> › <code>$${fmt(latest?.balance ?? user.balance)}</code>`,
        replyOpts
      );
    }

    const pool = QUIZ_BANK[mode];
    const item = pool[Math.floor(Math.random() * pool.length)];
    const mult = CONFIG.QUIZ_MULTIPLIERS[mode];
    const payout = amount * mult;
    const qzId = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`;
    const qNum = locked.daily.quizUsed;

    activeQuizzes.set(qzId, {
      userId,
      mode,
      bet: amount,
      mult,
      payout,
      correctIndex: item.a,
      correctText: item.o[item.a],
      answered: false,
    });

    const letters = ['A', 'B', 'C', 'D'];
    const kb = Markup.inlineKeyboard(
      item.o.map((opt, idx) => [Markup.button.callback(`${letters[idx]}. ${opt}`, `qz_ans_${qzId}_${idx}`)])
    );

    const text =
      `● 🧠 <b>${sb(`QUIZ · ${mode.toUpperCase()}`)}</b> ${QUIZ_MODE_ICON[mode]}\n` +
      `${TOP_DIV}\n` +
      `➤ <b>${sc('player')}</b> › ${esc(trimName(locked.name, 16))}\n` +
      `➤ <b>${sc('bet')}</b> › <code>$${fmt(amount)}</code> → <b>${sc('payout')}</b> › <code>$${fmt(payout)}</code> <i>(${mult}x)</i>\n` +
      `${MID_DIV}\n` +
      `❓ <b>${esc(item.q)}</b>\n` +
      `${MID_DIV}\n` +
      `<i>Sahi option chunein (${sc('question')} #${qNum}/${CONFIG.QUIZ_DAILY_LIMIT}):</i>`;

    try {
      await ctx.reply(text, { ...replyOpts, reply_markup: kb.reply_markup });
    } catch (sendErr) {
      activeQuizzes.delete(qzId);
      await User.updateOne(
        { telegramId: userId },
        { $inc: { balance: amount, 'daily.quizUsed': -1 } }
      ).catch(() => {});
      console.error('Quiz Send Error:', sendErr.message);
    }
  } finally {
    activeLocks.delete(`quiz_${userId}`);
  }
});

bot.action('act_open_quiz', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return ctx.answerCbQuery('Anonymous group supported nahi hai.');
  const user = await getUser(ctx.from);
  await ctx.answerCbQuery();
  return ctx.reply(buildQuizSyntaxText(user), { parse_mode: 'HTML' });
});

bot.action(/^qz_ans_([a-z0-9]+)_(\d)$/, async (ctx) => {
  const [, qzId, rawIdx] = ctx.match;
  const quiz = activeQuizzes.get(qzId);

  if (!quiz || quiz.answered) return ctx.answerCbQuery('Ye question khatam ho chuka hai.');
  if (String(ctx.from.id) !== quiz.userId) {
    return ctx.answerCbQuery('Ye kisi aur player ka quiz hai!', { show_alert: true });
  }

  quiz.answered = true;
  activeQuizzes.delete(qzId);

  const isRight = Number(rawIdx) === quiz.correctIndex;
  const xpGain = isRight ? CONFIG.XP.GAME_WIN : CONFIG.XP.GAME_PLAY;

  let updated;
  if (isRight) {
    updated = await User.findOneAndUpdate(
      { telegramId: quiz.userId },
      { $inc: { balance: quiz.payout, wins: 1, xp: xpGain } },
      { returnDocument: 'after' }
    );
  } else {
    [updated] = await Promise.all([
      User.findOneAndUpdate(
        { telegramId: quiz.userId },
        { $inc: { losses: 1, xp: xpGain } },
        { returnDocument: 'after' }
      ),
      GlobalState.updateOne({ _id: 'main' }, { $inc: { vault: quiz.bet } }, { upsert: true }),
    ]);
  }

  const beforeLv = getLevelInfo(updated.xp - xpGain);
  const lv = getLevelInfo(updated.xp);
  const left = Math.max(0, CONFIG.QUIZ_DAILY_LIMIT - updated.daily.quizUsed);
  const levelUpLine =
    lv.level > beforeLv.level
      ? `\n🎉 <b>${sc('level up')}</b> › Lv. ${beforeLv.level} → <b>Lv. ${lv.level}</b>`
      : '';

  const kb = Markup.inlineKeyboard([
    [
      Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
      Markup.button.callback(`✦ 🏆 ${sc('top')} ✦`, 'act_lb'),
    ],
  ]);

  if (isRight) {
    await ctx.answerCbQuery(`✅ Correct! +$${fmt(quiz.payout)} (${quiz.mult}x)`, { show_alert: true });
    const winText =
      `● ✅ <b>${sb('SAHI JAWAAB')}</b>\n` +
      `${TOP_DIV}\n` +
      `➤ <b>${sc('bet')}</b> › <code>$${fmt(quiz.bet)}</code> → <b>${sc('payout')}</b> › <code>$${fmt(quiz.payout)}</code> <i>(${quiz.mult}x)</i>\n` +
      `➤ <b>${sc('bonus xp')}</b> › <code>+${xpGain} XP</code>\n` +
      `➤ <b>${sc('balance')}</b> › <code>$${fmt(updated.balance)}</code> · Lv.${lv.level}${levelUpLine}\n` +
      `➤ <b>${sc('left today')}</b> › <code>${left}/${CONFIG.QUIZ_DAILY_LIMIT}</code>\n` +
      `${MID_DIV}\n` +
      `<i>Next: <code>/quiz easy 1000</code> · ${getTimestampIST()}</i>`;

    return ctx.editMessageText(winText, { parse_mode: 'HTML', reply_markup: kb.reply_markup }).catch(() =>
      ctx.reply(winText, { parse_mode: 'HTML', reply_markup: kb.reply_markup })
    );
  }

  await ctx.answerCbQuery(`❌ Galat jawaab! (-$${fmt(quiz.bet)})`, { show_alert: true });
  const loseText =
    `● ❌ <b>${sb('GALAT JAWAAB')}</b>\n` +
    `${TOP_DIV}\n` +
    `✔️ <b>${sc('answer')}</b> › <b>${esc(quiz.correctText)}</b>\n` +
    `➤ <b>${sc('lost bet')}</b> › <code>-$${fmt(quiz.bet)}</code> <i>(Vault)</i>\n` +
    `➤ <b>${sc('bonus xp')}</b> › <code>+${xpGain} XP</code>\n` +
    `➤ <b>${sc('balance')}</b> › <code>$${fmt(updated.balance)}</code> · Lv.${lv.level}${levelUpLine}\n` +
    `➤ <b>${sc('left today')}</b> › <code>${left}/${CONFIG.QUIZ_DAILY_LIMIT}</code>\n` +
    `${MID_DIV}\n` +
    `<i>Next: <code>/quiz easy 1000</code> · ${getTimestampIST()}</i>`;

  return ctx.editMessageText(loseText, { parse_mode: 'HTML', reply_markup: kb.reply_markup }).catch(() =>
    ctx.reply(loseText, { parse_mode: 'HTML', reply_markup: kb.reply_markup })
  );
});

// ==========================================
// 10. /bid [amount] [easy|medium|hard] — 3x3 MINES ARENA (NO AUTO-DELETE)
// ==========================================
function calcBidMultiplier(game) {
  return Number((game.opened.length * game.stepMult).toFixed(1));
}

function calcBidPayout(game) {
  const mult = calcBidMultiplier(game);
  return Math.floor(game.bet * mult);
}

function buildBidUsageText(user, errorMsg = '') {
  const bm = CONFIG.BID_MODES;
  const errLine = errorMsg ? `⚠️ <i>${esc(errorMsg)}</i>\n` : '';

  return (
    `『 💣 <b>${sb('MINES ARENA')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `${errLine}` +
    `▸ <b>${sc('syntax')}</b> › <code>/bid [amount] [mode]</code>\n` +
    `▸ <b>${sc('example')}</b> › <code>/bid 1000 hard</code>\n` +
    `${MID_DIV}\n` +
    `🟢 <b>${sc('easy')}</b> › <code>1 Bomb</code> · <code>+${bm.easy.stepMult.toFixed(1)}× / gem</code>\n` +
    `🟡 <b>${sc('medium')}</b> › <code>2 Bombs</code> · <code>+${bm.medium.stepMult.toFixed(1)}× / gem</code>\n` +
    `🔴 <b>${sc('hard')}</b> › <code>3 Bombs</code> · <code>+${bm.hard.stepMult.toFixed(1)}× / gem</code>\n` +
    `${MID_DIV}\n` +
    `▸ <b>${sc('min')}</b> › <code>$${fmt(CONFIG.BID_MIN_BET)}</code> · <b>${sc('max')}</b> › <code>$${fmt(CONFIG.BID_MAX_BET)}</code>\n` +
    `▸ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>`
  );
}

function buildMineBoardText(game) {
  const mult = calcBidMultiplier(game);
  const cashoutAmt = calcBidPayout(game);
  const playerLabel = esc(trimName(game.name, 14));

  return (
    `『 💣 <b>${sb(`MINES · ${game.modeLabel}`)}</b> 』 ${game.modeIcon}\n` +
    `${TOP_DIV}\n` +
    `<b>${playerLabel}</b> · <i><code>${game.bombs.length}</code> bombs · <code>${game.safeTotal}</code> safe cells</i>\n` +
    `<blockquote>▸ <b>${sc('stake')}</b> › <code>$${fmt(game.bet)}</code> · <b>${sc('step')}</b> › <code>+${game.stepMult.toFixed(1)}×/gem</code>\n` +
    `▸ <b>${sc('cleared')}</b> › <code>${game.opened.length}/${game.safeTotal}</code> · <b>${sc('mult')}</b> › <b>${mult.toFixed(1)}×</b>\n` +
    `▸ <b>${sc('cashout')}</b> › <b>$${fmt(cashoutAmt)}</b></blockquote>\n` +
    `${MID_DIV}\n` +
    `<i>Safe tile kholein — kabhi bhi cashout lock karein.</i>`
  );
}

function buildMineKeyboard(game, revealAll = false) {
  const rows = [];
  for (let r = 0; r < 3; r++) {
    const row = [];
    for (let c = 0; c < 3; c++) {
      const idx = r * 3 + c;
      let label = '⬜';
      if (game.opened.includes(idx)) {
        label = '💎';
      } else if (revealAll && game.bombs.includes(idx)) {
        label = '💥';
      }
      row.push(Markup.button.callback(label, `bid_c_${game.id}_${idx}`));
    }
    rows.push(row);
  }
  if (!revealAll) {
    const cashoutAmt = calcBidPayout(game);
    rows.push([
      Markup.button.callback(
        `✦ 💸 ${sc('cashout')} · $${fmt(cashoutAmt)} ✦`,
        `bid_out_${game.id}`
      ),
    ]);
  }
  return Markup.inlineKeyboard(rows);
}

bot.command('bid', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return;
  const userId = String(ctx.from.id);
  const replyOpts = {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
  };

  if (activeLocks.has(`bid_cmd_${userId}`)) {
    return ctx.reply(`⏳ <i>${sc('wait')} — game start ho raha hai.</i>`, replyOpts);
  }

  activeLocks.add(`bid_cmd_${userId}`);
  try {
    const user = await getUser(ctx.from);
    const parts = ctx.message.text.trim().split(/\s+/);

    if (parts.length < 2) {
      return ctx.reply(buildBidUsageText(user), replyOpts);
    }

    const rawAmount = parts[1] || '';
    const modeKey = (parts[2] || '').toLowerCase();
    const mode = CONFIG.BID_MODES[modeKey];

    if (parts.length !== 3 || !/^\d+$/.test(rawAmount) || !mode) {
      return ctx.reply(
        buildBidUsageText(user, 'Invalid syntax — sahi format follow karein.'),
        replyOpts
      );
    }

    const amount = Number(rawAmount);
    if (!Number.isSafeInteger(amount) || amount < CONFIG.BID_MIN_BET) {
      return ctx.reply(
        buildBidUsageText(user, `Minimum bet $${fmt(CONFIG.BID_MIN_BET)} hai.`),
        replyOpts
      );
    }
    if (amount > CONFIG.BID_MAX_BET) {
      return ctx.reply(
        buildBidUsageText(user, `Maximum bet $${fmt(CONFIG.BID_MAX_BET)} (1 lakh) hai.`),
        replyOpts
      );
    }

    const locked = await User.findOneAndUpdate(
      { telegramId: userId, balance: { $gte: amount } },
      { $inc: { balance: -amount } },
      { returnDocument: 'after' }
    );

    if (!locked) {
      return ctx.reply(
        `『 ❌ <b>${sb('LOW BALANCE')}</b> 』\n` +
          `${MID_DIV}\n` +
          `▸ <b>${sc('required')}</b> › <code>$${fmt(amount)}</code>\n` +
          `▸ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>`,
        replyOpts
      );
    }

    const bombs = [];
    while (bombs.length < mode.bombs) {
      const pos = Math.floor(Math.random() * 9);
      if (!bombs.includes(pos)) bombs.push(pos);
    }

    const gameId = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`;
    const game = {
      id: gameId,
      userId,
      name: locked.name,
      modeKey,
      modeLabel: mode.label,
      modeIcon: mode.icon,
      bet: amount,
      stepMult: mode.stepMult,
      bombs,
      safeTotal: 9 - mode.bombs,
      opened: [],
      active: true,
      busy: false,
    };
    activeMines.set(gameId, game);

    try {
      await ctx.reply(buildMineBoardText(game), {
        ...replyOpts,
        reply_markup: buildMineKeyboard(game).reply_markup,
      });
    } catch (sendErr) {
      activeMines.delete(gameId);
      await User.updateOne({ telegramId: userId }, { $inc: { balance: amount } }).catch(() => {});
      throw sendErr;
    }
  } finally {
    activeLocks.delete(`bid_cmd_${userId}`);
  }
});

bot.action('act_open_bid', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return ctx.answerCbQuery('Anonymous group supported nahi hai.');
  const user = await getUser(ctx.from);
  await ctx.answerCbQuery();
  return ctx.reply(buildBidUsageText(user), { parse_mode: 'HTML' });
});

bot.action(/^bid_c_([a-z0-9]+)_(\d)$/, async (ctx) => {
  const [, gameId, rawIdx] = ctx.match;
  const idx = Number(rawIdx);
  const game = activeMines.get(gameId);

  if (!game || !game.active) return ctx.answerCbQuery('Ye game band ho chuka hai.');
  if (game.busy) return ctx.answerCbQuery('⏳ Wait karein...');
  if (String(ctx.from.id) !== game.userId) {
    return ctx.answerCbQuery('Ye game kisi aur player ka hai!', { show_alert: true });
  }
  if (game.opened.includes(idx)) return ctx.answerCbQuery('Ye tile pehle se khula hai!');

  game.busy = true;
  try {
    if (game.bombs.includes(idx)) {
      game.active = false;
      activeMines.delete(gameId);

      const [updatedUser] = await Promise.all([
        User.findOneAndUpdate(
          { telegramId: game.userId },
          { $inc: { losses: 1, bidLosses: 1, xp: CONFIG.XP.GAME_PLAY } },
          { returnDocument: 'after' }
        ),
        GlobalState.updateOne({ _id: 'main' }, { $inc: { vault: game.bet } }, { upsert: true }),
      ]);

      await ctx.answerCbQuery('💥 BOOM! Bomb par click ho gaya!', { show_alert: true });
      const boomText =
        `『 💥 <b>${sb('BOOM · GAME OVER')}</b> 』\n` +
        `${TOP_DIV}\n` +
        `<b>${esc(trimName(game.name, 14))}</b> · ${game.modeIcon} <i>${game.modeLabel}</i>\n` +
        `<blockquote>▸ <b>${sc('lost stake')}</b> › <code>-$${fmt(game.bet)}</code> <i>(→ Vault)</i>\n` +
        `▸ <b>${sc('cleared')}</b> › <code>${game.opened.length}/${game.safeTotal}</code>\n` +
        `▸ <b>${sc('bonus xp')}</b> › <code>+${CONFIG.XP.GAME_PLAY} XP</code></blockquote>\n` +
        `${MID_DIV}\n` +
        `▸ <b>${sc('balance')}</b> › <code>$${fmt(updatedUser.balance)}</code>\n` +
        `<i>Again: <code>/bid ${game.bet} ${game.modeKey}</code></i>`;

      return ctx.editMessageText(boomText, {
        parse_mode: 'HTML',
        reply_markup: buildMineKeyboard(game, true).reply_markup,
      });
    }

    game.opened.push(idx);
    const mult = calcBidMultiplier(game);
    const payout = calcBidPayout(game);

    if (game.opened.length === game.safeTotal) {
      game.active = false;
      activeMines.delete(gameId);

      const updatedUser = await User.findOneAndUpdate(
        { telegramId: game.userId },
        { $inc: { balance: payout, wins: 1, bidWins: 1, xp: CONFIG.XP.GAME_WIN } },
        { returnDocument: 'after' }
      );

      await ctx.answerCbQuery(`🏆 ALL CLEAR! Won $${fmt(payout)} (${mult.toFixed(1)}×)`, { show_alert: true });
      const winText =
        `『 🏆 <b>${sb('PERFECT CLEAR')}</b> 』\n` +
        `${TOP_DIV}\n` +
        `<b>${esc(trimName(game.name, 14))}</b> · ${game.modeIcon} <i>${game.modeLabel}</i>\n` +
        `<blockquote>▸ <b>${sc('stake')}</b> › <code>$${fmt(game.bet)}</code> → <b>${mult.toFixed(1)}×</b>\n` +
        `▸ <b>${sc('auto cashout')}</b> › <code>+$${fmt(payout)}</code>\n` +
        `▸ <b>${sc('bonus xp')}</b> › <code>+${CONFIG.XP.GAME_WIN} XP</code></blockquote>\n` +
        `${MID_DIV}\n` +
        `▸ <b>${sc('balance')}</b> › <code>$${fmt(updatedUser.balance)}</code>\n` +
        `<i>Again: <code>/bid ${game.bet} ${game.modeKey}</code></i>`;

      return ctx.editMessageText(winText, {
        parse_mode: 'HTML',
        reply_markup: buildMineKeyboard(game, true).reply_markup,
      });
    }

    await ctx.answerCbQuery(`💎 ${mult.toFixed(1)}× · $${fmt(payout)}`);
    return ctx.editMessageText(buildMineBoardText(game), {
      parse_mode: 'HTML',
      reply_markup: buildMineKeyboard(game).reply_markup,
    });
  } finally {
    game.busy = false;
  }
});

bot.action(/^bid_out_([a-z0-9]+)$/, async (ctx) => {
  const game = activeMines.get(ctx.match[1]);
  if (!game || !game.active) return ctx.answerCbQuery('Game already ended.');
  if (game.busy) return ctx.answerCbQuery('⏳ Wait karein...');
  if (String(ctx.from.id) !== game.userId) {
    return ctx.answerCbQuery('Ye game kisi aur player ka hai!', { show_alert: true });
  }
  if (game.opened.length === 0) {
    return ctx.answerCbQuery('Kam se kam 1 safe tile kholein pehle!', { show_alert: true });
  }

  game.busy = true;
  game.active = false;
  activeMines.delete(game.id);

  try {
    const mult = calcBidMultiplier(game);
    const payout = calcBidPayout(game);
    const updatedUser = await User.findOneAndUpdate(
      { telegramId: game.userId },
      { $inc: { balance: payout, wins: 1, bidWins: 1, xp: CONFIG.XP.GAME_WIN } },
      { returnDocument: 'after' }
    );

    await ctx.answerCbQuery(`💸 Cashed out $${fmt(payout)} (${mult.toFixed(1)}×)!`, { show_alert: true });
    const outText =
      `『 ✅ <b>${sb('CASHOUT LOCKED')}</b> 』\n` +
      `${TOP_DIV}\n` +
      `<b>${esc(trimName(game.name, 14))}</b> · ${game.modeIcon} <i>${game.modeLabel}</i>\n` +
      `<blockquote>▸ <b>${sc('stake')}</b> › <code>$${fmt(game.bet)}</code> → <b>${mult.toFixed(1)}×</b>\n` +
      `▸ <b>${sc('payout')}</b> › <code>+$${fmt(payout)}</code>\n` +
      `▸ <b>${sc('gems')}</b> › <code>${game.opened.length}/${game.safeTotal}</code> · <code>+${CONFIG.XP.GAME_WIN} XP</code></blockquote>\n` +
      `${MID_DIV}\n` +
      `▸ <b>${sc('balance')}</b> › <code>$${fmt(updatedUser.balance)}</code>\n` +
      `<i>Again: <code>/bid ${game.bet} ${game.modeKey}</code></i>`;

    return ctx.editMessageText(outText, {
      parse_mode: 'HTML',
      reply_markup: buildMineKeyboard(game, true).reply_markup,
    });
  } finally {
    game.busy = false;
  }
});

// ==========================================
// 11 & 12. /auction & /betcard — COMING SOON
// ==========================================
function buildAuctionComingSoonView(featureLabel = 'CARD AUCTION') {
  const text =
    `『 🏛️ <b>${sb(featureLabel)}</b> 』\n` +
    `${TOP_DIV}\n` +
    `⏳ <b>${sb('COMING SOON')}</b>\n` +
    `<blockquote><i>Live anime card auctions & bidding abhi under construction hain.\n` +
    `Baad me naye updates ke saath open honge.</i></blockquote>\n` +
    `${MID_DIV}\n` +
    `<i>${sc('aniverse arena')} · ${getTimestampIST()}</i>`;

  const keyboard = Markup.inlineKeyboard([
    [
      Markup.button.callback(`✦ 🛍️ ${sc('store')} ✦`, 'act_store'),
      Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
    ],
  ]);

  return { text, keyboard };
}

bot.command('auction', async (ctx) => {
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  const { text, keyboard } = buildAuctionComingSoonView('CARD AUCTION');
  const sent = await ctx.reply(text, {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
    reply_markup: keyboard.reply_markup,
  });
  trackBotMessage(sent);
});

bot.action('act_auction', async (ctx) => {
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  touchCallbackMessage(ctx);
  await ctx.answerCbQuery('⏳ Auction Coming Soon!');
  const { text, keyboard } = buildAuctionComingSoonView('CARD AUCTION');
  const sent = await ctx.reply(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup });
  trackBotMessage(sent);
});

bot.action('ref_auction', async (ctx) => {
  const { text, keyboard } = buildAuctionComingSoonView('CARD AUCTION');
  await safeEdit(ctx, text, keyboard, '⏳ Coming Soon');
});

bot.command('betcard', async (ctx) => {
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  const { text, keyboard } = buildAuctionComingSoonView('BET CARD');
  const sent = await ctx.reply(text, {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
    reply_markup: keyboard.reply_markup,
  });
  trackBotMessage(sent);
});

// ==========================================
// 13. /trade — COMING SOON
// ==========================================
function buildTradeComingSoonView() {
  const text =
    `『 🛒 <b>${sb('TRADE MARKET')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `⏳ <b>${sb('COMING SOON')}</b>\n` +
    `<blockquote><i>Player-to-player card trading abhi under construction hai.\n` +
    `Baad me naye updates ke saath open hoga.</i></blockquote>\n` +
    `${MID_DIV}\n` +
    `<i>${sc('aniverse arena')} · ${getTimestampIST()}</i>`;

  const keyboard = Markup.inlineKeyboard([
    [
      Markup.button.callback(`✦ 🛍️ ${sc('store')} ✦`, 'act_store'),
      Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
    ],
  ]);

  return { text, keyboard };
}

bot.command('trade', async (ctx) => {
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  const { text, keyboard } = buildTradeComingSoonView();
  const sent = await ctx.reply(text, {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
    reply_markup: keyboard.reply_markup,
  });
  trackBotMessage(sent);
});

bot.action('act_trade', async (ctx) => {
  if (!isAnonymousGroupActor(ctx)) await getUser(ctx.from);
  touchCallbackMessage(ctx);
  await ctx.answerCbQuery('⏳ Trade Coming Soon!');
  const { text, keyboard } = buildTradeComingSoonView();
  const sent = await ctx.reply(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup });
  trackBotMessage(sent);
});

bot.action('ref_trade', async (ctx) => {
  const { text, keyboard } = buildTradeComingSoonView();
  await safeEdit(ctx, text, keyboard, '⏳ Coming Soon');
});

bot.action(/^trd_buy_(T\d+)$/, async (ctx) => {
  touchCallbackMessage(ctx);
  return ctx.answerCbQuery('⏳ Trade Market Coming Soon!', { show_alert: true });
});

// ==========================================
// 14. /transfer — UNLIMITED · MIN $1 · 5% TAX TO VAULT
// ==========================================
function buildTransferUsageText(user, errorMsg = '') {
  const taxPct = getTransferTaxPctText();
  const errLine = errorMsg ? `⚠️ <i>${esc(errorMsg)}</i>\n` : '';

  return (
    `『 💸 <b>${sb('TRANSFER')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `${errLine}` +
    `▸ <b>${sc('syntax')}</b> › <code>/transfer @user [amount]</code>\n` +
    `▸ <b>${sc('reply')}</b> › <code>/transfer [amount]</code>\n` +
    `▸ <b>${sc('example')}</b> › <code>/transfer @lucius 10000</code>\n` +
    `${MID_DIV}\n` +
    `▸ <b>${sc('min')}</b> › <code>$${fmt(CONFIG.TRANSFER_MIN_AMOUNT)}</code> · <b>${sc('max')}</b> › <i>Unlimited</i>\n` +
    `▸ <b>${sc('tax')}</b> › <b>${taxPct}</b> <i>(→ Vault)</i> · <b>${sc('limit')}</b> › <i>None</i>\n` +
    `▸ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>`
  );
}

function buildTransferConfirmCard(txn) {
  const sName = esc(trimName(txn.senderName, 14));
  const rName = esc(trimName(txn.receiverName, 14));
  const sHandle = txn.senderUsername ? `<code>@${esc(txn.senderUsername)}</code> · ` : '';
  const rHandle = txn.receiverUsername ? `<code>@${esc(txn.receiverUsername)}</code> · ` : '';
  const { tax, label: feeLabel } = getTransferFee(txn.amount);
  const receives = txn.amount - tax;

  return (
    `『 💸 <b>${sb('TRANSFER CONFIRM')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `<blockquote>📤 <b>${sName}</b> · <i>Lv.${txn.senderLevel} ${esc(txn.senderTitle)}</i>\n` +
    `   ↳ ${sHandle}Bal <code>$${fmt(txn.senderBalPreview)}</code>\n` +
    `\n` +
    `⬦ ───── 💸 ───── ⬦\n` +
    `\n` +
    `📥 <b>${rName}</b> · <i>Lv.${txn.receiverLevel} ${esc(txn.receiverTitle)}</i>\n` +
    `   ↳ ${rHandle}Bal <code>$${fmt(txn.receiverBalPreview)}</code></blockquote>\n` +
    `${MID_DIV}\n` +
    `▸ <b>${sc('amount')}</b> › <code>$${fmt(txn.amount)}</code>\n` +
    `▸ <b>${sc('tax')}</b> › ${feeLabel}\n` +
    `▸ <b>${sc('receives')}</b> › <code>$${fmt(receives)}</code>\n` +
    `▸ <b>${sc('expires')}</b> › <code>2m</code> · <i>${sc('unlimited')}</i>\n` +
    `${MID_DIV}\n` +
    `<i>${sName} — confirm karne ke liye niche click karein.</i>`
  );
}

bot.command('transfer', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return;
  const senderId = String(ctx.from.id);
  const replyOpts = {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
  };

  if (activeLocks.has(`txn_cmd_${senderId}`)) {
    const sent = await ctx.reply(`⏳ <i>${sc('wait')} — pehla transfer ticket ban raha hai.</i>`, replyOpts);
    return trackBotMessage(sent);
  }

  activeLocks.add(`txn_cmd_${senderId}`);
  try {
    await cleanupExpiredTransfers();
    const sender = await getUser(ctx.from);
    const parts = ctx.message.text.trim().split(/\s+/);

    if (parts.length < 2) {
      const sent = await ctx.reply(buildTransferUsageText(sender), replyOpts);
      return trackBotMessage(sent);
    }

    let receiver = null;
    let rawAmount = '';

    if (ctx.message.reply_to_message?.from) {
      if (ctx.message.reply_to_message.from.is_bot || String(ctx.message.reply_to_message.from.id) === ANON_GROUP_ID) {
        const sent = await ctx.reply(buildTransferUsageText(sender, 'Is account ko transfer nahi kar sakte.'), replyOpts);
        return trackBotMessage(sent);
      }
      if (parts.length !== 2) {
        const sent = await ctx.reply(
          buildTransferUsageText(sender, 'Reply karke sirf /transfer [amount] likhein.'),
          replyOpts
        );
        return trackBotMessage(sent);
      }
      receiver = await getUser(ctx.message.reply_to_message.from);
      rawAmount = parts[1];
    } else if (parts[1].startsWith('@')) {
      if (parts.length !== 3) {
        const sent = await ctx.reply(
          buildTransferUsageText(sender, 'Sahi format: /transfer @user [amount]'),
          replyOpts
        );
        return trackBotMessage(sent);
      }
      const uname = parts[1].slice(1).toLowerCase();
      receiver = await User.findOne({ username: uname, ...EXCLUDED_USER_FILTER });
      if (!receiver) {
        const sent = await ctx.reply(
          buildTransferUsageText(sender, 'Ye user bot me registered nahi hai. Unke msg par reply karein.'),
          replyOpts
        );
        return trackBotMessage(sent);
      }
      rawAmount = parts[2];
    } else {
      const sent = await ctx.reply(
        buildTransferUsageText(sender, 'Kisi ke msg par reply karein ya @username likhein.'),
        replyOpts
      );
      return trackBotMessage(sent);
    }

    if (receiver.telegramId === sender.telegramId) {
      const sent = await ctx.reply(buildTransferUsageText(sender, 'Khud ko transfer nahi kar sakte.'), replyOpts);
      return trackBotMessage(sent);
    }

    if (!/^\d+$/.test(rawAmount)) {
      const sent = await ctx.reply(
        buildTransferUsageText(sender, `Sahi amount likhein (min $${fmt(CONFIG.TRANSFER_MIN_AMOUNT)}).`),
        replyOpts
      );
      return trackBotMessage(sent);
    }

    const amount = Number(rawAmount);
    if (!Number.isSafeInteger(amount) || amount < CONFIG.TRANSFER_MIN_AMOUNT) {
      const sent = await ctx.reply(
        buildTransferUsageText(sender, `Minimum transfer $${fmt(CONFIG.TRANSFER_MIN_AMOUNT)} hai.`),
        replyOpts
      );
      return trackBotMessage(sent);
    }

    const pending = findUserPendingTransfer(sender.telegramId);
    if (pending) {
      const sent = await ctx.reply(
        `『 ⏳ <b>${sb('PENDING TRANSFER')}</b> 』\n` +
          `${MID_DIV}\n` +
          `<i>Aapka <code>#${pending.id}</code> abhi pending hai — pehle use Confirm ya Cancel karein.</i>`,
        replyOpts
      );
      return trackBotMessage(sent);
    }

    if (sender.balance < amount) {
      const sent = await ctx.reply(
        `『 ❌ <b>${sb('LOW BALANCE')}</b> 』\n` +
          `${MID_DIV}\n` +
          `▸ <b>${sc('required')}</b> › <code>$${fmt(amount)}</code>\n` +
          `▸ <b>${sc('balance')}</b> › <code>$${fmt(sender.balance)}</code>`,
        replyOpts
      );
      return trackBotMessage(sent);
    }

    const sLv = getLevelInfo(sender.xp);
    const rLv = getLevelInfo(receiver.xp);
    const txnId =
      'TX' +
      Date.now().toString(36).slice(-4).toUpperCase() +
      Math.random().toString(36).slice(2, 4).toUpperCase();

    const txn = {
      id: txnId,
      status: 'pending',
      createdAt: Date.now(),
      chatId: ctx.chat.id,
      msgId: null,
      senderId: sender.telegramId,
      senderName: sender.name,
      senderUsername: sender.username || '',
      senderLevel: sLv.level,
      senderTitle: getDisplayTitle(sender),
      senderBalPreview: sender.balance,
      receiverId: receiver.telegramId,
      receiverName: receiver.name,
      receiverUsername: receiver.username || '',
      receiverLevel: rLv.level,
      receiverTitle: getDisplayTitle(receiver),
      receiverBalPreview: receiver.balance,
      amount,
    };

    const kb = Markup.inlineKeyboard([
      [Markup.button.callback(`✦ ✓ ${sc('confirm send')} ✦`, `txn_ok_${txnId}`)],
      [Markup.button.callback(`✕ ${sc('cancel')}`, `txn_no_${txnId}`)],
    ]);

    activeTransfers.set(txnId, txn);
    try {
      const sent = await ctx.reply(buildTransferConfirmCard(txn), {
        ...replyOpts,
        reply_markup: kb.reply_markup,
      });
      txn.msgId = sent.message_id;
      trackBotMessage(sent);
    } catch (sendErr) {
      activeTransfers.delete(txnId);
      throw sendErr;
    }
  } finally {
    activeLocks.delete(`txn_cmd_${senderId}`);
  }
});

bot.action(/^txn_no_(TX[A-Z0-9]+)$/, async (ctx) => {
  await cleanupExpiredTransfers();
  const txn = activeTransfers.get(ctx.match[1]);
  if (!txn || txn.status !== 'pending') {
    return ctx.answerCbQuery('Ye transfer expire ya complete ho chuka hai.', { show_alert: true });
  }
  if (String(ctx.from.id) !== txn.senderId) {
    return ctx.answerCbQuery('Sirf sender hi cancel kar sakte hain!', { show_alert: true });
  }

  txn.status = 'cancelled';
  activeTransfers.delete(txn.id);
  await ctx.answerCbQuery('Transfer cancelled.');

  await ctx
    .editMessageText(
      `『 ✕ <b>${sb('TRANSFER CANCELLED')}</b> 』\n` +
        `${MID_DIV}\n` +
        `<i><code>#${txn.id}</code> cancel ho gaya — koi $ nahi kata.</i>`,
      { parse_mode: 'HTML' }
    )
    .catch(() => {});
  touchCallbackMessage(ctx);
});

bot.action(/^txn_ok_(TX[A-Z0-9]+)$/, async (ctx) => {
  await cleanupExpiredTransfers();
  const txn = activeTransfers.get(ctx.match[1]);
  if (!txn || txn.status !== 'pending') {
    return ctx.answerCbQuery('Ye transfer expire ya complete ho chuka hai.', { show_alert: true });
  }
  if (String(ctx.from.id) !== txn.senderId) {
    return ctx.answerCbQuery('Sirf sender hi confirm kar sakte hain!', { show_alert: true });
  }

  txn.status = 'processing';
  activeTransfers.delete(txn.id);

  try {
    await getUser(ctx.from);
    const { tax, label: feeLabel } = getTransferFee(txn.amount);
    const received = txn.amount - tax;

    const updatedSender = await User.findOneAndUpdate(
      { telegramId: txn.senderId, balance: { $gte: txn.amount } },
      { $inc: { balance: -txn.amount } },
      { returnDocument: 'after' }
    );

    if (!updatedSender) {
      await ctx.answerCbQuery('Balance kam pad gaya!', { show_alert: true });
      await ctx
        .editMessageText(
          `『 ❌ <b>${sb('TRANSFER FAILED')}</b> 』\n` +
            `${MID_DIV}\n` +
            `<i>Sender ka balance ab sufficient nahi hai.</i>`,
          { parse_mode: 'HTML' }
        )
        .catch(() => {});
      touchCallbackMessage(ctx);
      return;
    }

    const updatedReceiver = await User.findOneAndUpdate(
      { telegramId: txn.receiverId },
      { $inc: { balance: received } },
      { returnDocument: 'after' }
    );

    if (!updatedReceiver) {
      await User.updateOne({ telegramId: txn.senderId }, { $inc: { balance: txn.amount } });
      await ctx.answerCbQuery('Receiver account nahi mila — $ refund ho gaye.', { show_alert: true });
      await ctx
        .editMessageText(
          `『 ❌ <b>${sb('TRANSFER FAILED')}</b> 』\n${MID_DIV}\n<i>Receiver record nahi mila — aapka <code>$${fmt(txn.amount)}</code> refund ho gaya.</i>`,
          { parse_mode: 'HTML' }
        )
        .catch(() => {});
      touchCallbackMessage(ctx);
      return;
    }

    if (tax > 0) {
      await GlobalState.updateOne({ _id: 'main' }, { $inc: { vault: tax } }, { upsert: true });
    }

    const sName = esc(trimName(updatedSender.name, 14));
    const rName = esc(trimName(updatedReceiver.name, 14));
    const ts = getTimestampIST();

    await ctx.answerCbQuery(`✅ $${fmt(received)} sent (Tax $${fmt(tax)})!`);

    bot.telegram
      .sendMessage(
        txn.receiverId,
        `『 📥 <b>${sb('MONEY RECEIVED')}</b> 』\n` +
          `${MID_DIV}\n` +
          `<b>${sName}</b> ne aapko <code>+$${fmt(received)}</code> transfer kiye!\n` +
          `▸ <b>${sc('sent')}</b> › <code>$${fmt(txn.amount)}</code> · <b>${sc('tax')}</b> › ${feeLabel}\n` +
          `▸ <b>${sc('receipt')}</b> › <code>#${txn.id}</code>\n` +
          `▸ <b>${sc('balance')}</b> › <code>$${fmt(updatedReceiver.balance)}</code>`,
        { parse_mode: 'HTML' }
      )
      .catch(() => {});

    const receiptText =
      `『 ✅ <b>${sb('TRANSFER COMPLETE')}</b> 』\n` +
      `${TOP_DIV}\n` +
      `<b>${sc('receipt')}</b> <code>#${txn.id}</code>\n` +
      `<blockquote>📤 <b>${sName}</b> → 📥 <b>${rName}</b>\n` +
      `▸ <b>${sc('amount')}</b> › <code>$${fmt(txn.amount)}</code>\n` +
      `▸ <b>${sc('tax')}</b> › ${feeLabel}\n` +
      `▸ <b>${sc('received')}</b> › <code>+$${fmt(received)}</code></blockquote>\n` +
      `${MID_DIV}\n` +
      `▸ <b>${sc('your balance')}</b> › <code>$${fmt(updatedSender.balance)}</code>\n` +
      `▸ <b>${sc('time')}</b> › <code>${ts}</code>\n` +
      `${MID_DIV}\n` +
      `<i>${sc('aniverse arena · verified receipt')}</i>`;

    const receiptKb = Markup.inlineKeyboard([
      [
        Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
        Markup.button.callback(`✦ 🏆 ${sc('top')} ✦`, 'act_lb'),
      ],
    ]);

    return ctx
      .editMessageText(receiptText, {
        parse_mode: 'HTML',
        reply_markup: receiptKb.reply_markup,
      })
      .then(() => touchCallbackMessage(ctx))
      .catch(async () => {
        const sent = await ctx.reply(receiptText, {
          parse_mode: 'HTML',
          reply_markup: receiptKb.reply_markup,
        });
        trackBotMessage(sent);
      });
  } catch (err) {
    console.error('Transfer Confirm Error:', err.message);
  }
});

// ==========================================
// 15. /store — ANIVERSE STORE (10 TITLES + 3 CATEGORIES)
// ==========================================
function buildStoreMainView(user) {
  const activeTitle = getDisplayTitle(user);
  const ownedCount = (user.ownedTitles || []).length;
  const invCount = (user.inventory || []).length;

  const text =
    `『 🛍️ <b>${sb('ANIVERSE STORE')}</b> 』\n` +
    `${TOP_DIV}\n` +
    `▸ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>\n` +
    `▸ <b>${sc('equipped')}</b> › <b>${esc(activeTitle)}</b>\n` +
    `▸ <b>${sc('titles')}</b> › <code>${ownedCount}/${STORE_TITLES.length}</code> · <b>${sc('items')}</b> › <code>${invCount}</code>\n` +
    `${MID_DIV}\n` +
    `<i>Category chunein aur items inspect ya buy karein:</i>`;

  const keyboard = Markup.inlineKeyboard([
    [
      Markup.button.callback(`✦ 👑 ${sc('titles')} (10) ✦`, 'st_cat_titles'),
      Markup.button.callback(`✦ ⚡ ${sc('artifacts')} ✦`, 'st_cat_artifacts'),
    ],
    [
      Markup.button.callback(`✦ 🌀 ${sc('auras')} ✦`, 'st_cat_auras'),
      Markup.button.callback(`✦ 🎟️ ${sc('passes')} ✦`, 'st_cat_passes'),
    ],
    [
      Markup.button.callback(`✦ 👤 ${sc('profile')} ✦`, 'act_rank'),
      Markup.button.callback(`↻ ${sc('refresh')}`, 'st_home'),
    ],
  ]);

  return { text, keyboard };
}

function buildStoreCategoryView(catKey, user) {
  const cat = STORE_CATEGORIES[catKey] || STORE_CATEGORIES.titles;
  const items = catKey === 'titles' ? STORE_TITLES : STORE_ITEMS[catKey] || [];
  const ownedSet = new Set(catKey === 'titles' ? user.ownedTitles || [] : user.inventory || []);

  const text =
    `『 ${cat.icon} <b>${sb(cat.title)}</b> 』\n` +
    `${TOP_DIV}\n` +
    `▸ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>\n` +
    `▸ <b>${sc('equipped')}</b> › <b>${esc(getDisplayTitle(user))}</b>\n` +
    `<i>${esc(cat.subtitle)}</i>\n` +
    `${MID_DIV}\n` +
    `<i>Item par tap karke details, equip ya buy dekhein:</i>`;

  const rows = items.map((it) => {
    let statusTag = `$${fmt(it.price)}`;
    if (catKey === 'titles') {
      if (user.equippedTitle === it.id) statusTag = 'EQUIPPED';
      else if (ownedSet.has(it.id)) statusTag = 'OWNED';
    } else if (ownedSet.has(it.id)) {
      statusTag = 'OWNED';
    }
    return [
      Markup.button.callback(
        `✦ ${it.emoji} ${it.name} — ${statusTag} ✦`,
        `st_itm_${catKey}_${it.id}`
      ),
    ];
  });

  rows.push([
    Markup.button.callback(`‹ ${sc('back to store')}`, 'st_home'),
    Markup.button.callback(`↻ ${sc('refresh')}`, `st_cat_${catKey}`),
  ]);

  return { text, keyboard: Markup.inlineKeyboard(rows) };
}

function buildStoreItemView(catKey, itemId, user) {
  const cat = STORE_CATEGORIES[catKey] || STORE_CATEGORIES.titles;
  const item = findStoreItem(catKey, itemId);
  if (!item) return buildStoreMainView(user);

  const isTitle = catKey === 'titles';
  const owned = isTitle
    ? (user.ownedTitles || []).includes(item.id)
    : (user.inventory || []).includes(item.id);
  const isEquipped = isTitle && user.equippedTitle === item.id;

  const statusText = isEquipped
    ? '✅ Equipped'
    : owned
      ? '🎒 Owned'
      : '🔒 Locked';

  const text =
    `『 ${item.emoji} <b>${sb(item.name.toUpperCase())}</b> 』\n` +
    `${TOP_DIV}\n` +
    `▸ <b>${sc('category')}</b> › ${cat.icon} ${esc(cat.title)}\n` +
    `▸ <b>${sc('tier')}</b> › <code>${esc(item.tier)}</code>\n` +
    `▸ <b>${sc('price')}</b> › <code>$${fmt(item.price)}</code>\n` +
    `▸ <b>${sc('status')}</b> › <b>${statusText}</b>\n` +
    `${MID_DIV}\n` +
    `<blockquote><i>${esc(item.desc)}</i></blockquote>\n` +
    `▸ <b>${sc('balance')}</b> › <code>$${fmt(user.balance)}</code>`;

  const rows = [];
  if (isTitle && owned) {
    if (!isEquipped) {
      rows.push([Markup.button.callback(`✦ ⚡ ${sc('equip title')} ✦`, `st_eq_${item.id}`)]);
    }
  } else if (!owned) {
    rows.push([
      Markup.button.callback(
        `✦ 💳 ${sc('buy')} · $${fmt(item.price)} ✦`,
        `st_buy_${catKey}_${item.id}`
      ),
    ]);
  }
  rows.push([Markup.button.callback(`‹ ${sc('back to')} ${sc(cat.title)}`, `st_cat_${catKey}`)]);

  return { text, keyboard: Markup.inlineKeyboard(rows) };
}

bot.command('store', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return;
  const user = await getUser(ctx.from);
  const { text, keyboard } = buildStoreMainView(user);
  const sent = await ctx.reply(text, {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
    reply_markup: keyboard.reply_markup,
  });
  trackBotMessage(sent);
});

bot.action('act_store', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return ctx.answerCbQuery('Anonymous group supported nahi hai.');
  const user = await getUser(ctx.from);
  touchCallbackMessage(ctx);
  await ctx.answerCbQuery();
  const { text, keyboard } = buildStoreMainView(user);
  const sent = await ctx.reply(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup });
  trackBotMessage(sent);
});

bot.action('st_home', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return ctx.answerCbQuery('Anonymous group supported nahi hai.');
  const user = await getUser(ctx.from);
  const { text, keyboard } = buildStoreMainView(user);
  await safeEdit(ctx, text, keyboard, 'Store updated');
});

bot.action(/^st_cat_(titles|artifacts|auras|passes)$/, async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return ctx.answerCbQuery('Anonymous group supported nahi hai.');
  const catKey = ctx.match[1];
  const user = await getUser(ctx.from);
  const { text, keyboard } = buildStoreCategoryView(catKey, user);
  await safeEdit(ctx, text, keyboard, `${STORE_CATEGORIES[catKey].title}`);
});

bot.action(/^st_itm_(titles|artifacts|auras|passes)_([A-Z]\d+)$/, async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return ctx.answerCbQuery('Anonymous group supported nahi hai.');
  const [, catKey, itemId] = ctx.match;
  const user = await getUser(ctx.from);
  const { text, keyboard } = buildStoreItemView(catKey, itemId, user);
  await safeEdit(ctx, text, keyboard, 'Item details');
});

bot.action(/^st_eq_(T\d+)$/, async (ctx) => {
  const titleId = ctx.match[1];
  const titleObj = findStoreItem('titles', titleId);
  if (!titleObj) return ctx.answerCbQuery('Title not found.', { show_alert: true });

  const updated = await User.findOneAndUpdate(
    { telegramId: String(ctx.from.id), ownedTitles: titleId },
    { $set: { equippedTitle: titleId } },
    { returnDocument: 'after' }
  );
  if (!updated) {
    return ctx.answerCbQuery('Pehle ye title store se buy karein!', { show_alert: true });
  }

  const { text, keyboard } = buildStoreItemView('titles', titleId, updated);
  await safeEdit(ctx, text, keyboard, `Equipped ${titleObj.name}!`);
});

bot.action(/^st_buy_(titles|artifacts|auras|passes)_([A-Z]\d+)$/, async (ctx) => {
  const [, catKey, itemId] = ctx.match;
  const userId = String(ctx.from.id);
  const lockKey = `store_${userId}`;

  if (activeLocks.has(lockKey)) {
    return ctx.answerCbQuery('⏳ Purchase chal rahi hai...');
  }

  const item = findStoreItem(catKey, itemId);
  if (!item) return ctx.answerCbQuery('Item not found.', { show_alert: true });

  activeLocks.add(lockKey);
  try {
    await getUser(ctx.from);
    const isTitle = catKey === 'titles';

    const filter = isTitle
      ? { telegramId: userId, balance: { $gte: item.price }, ownedTitles: { $ne: item.id } }
      : { telegramId: userId, balance: { $gte: item.price }, inventory: { $ne: item.id } };

    const update = isTitle
      ? { $inc: { balance: -item.price }, $addToSet: { ownedTitles: item.id }, $set: { equippedTitle: item.id } }
      : { $inc: { balance: -item.price }, $addToSet: { inventory: item.id } };

    const updated = await User.findOneAndUpdate(filter, update, { returnDocument: 'after' });
    if (!updated) {
      const fresh = await User.findOne({ telegramId: userId });
      const alreadyOwned = isTitle
        ? (fresh?.ownedTitles || []).includes(item.id)
        : (fresh?.inventory || []).includes(item.id);
      return ctx.answerCbQuery(
        alreadyOwned ? 'Ye item aapke paas pehle se hai!' : `Kam balance! $${fmt(item.price)} chahiye.`,
        { show_alert: true }
      );
    }

    await GlobalState.updateOne({ _id: 'main' }, { $inc: { vault: item.price } }, { upsert: true });

    const { text, keyboard } = buildStoreItemView(catKey, item.id, updated);
    await safeEdit(
      ctx,
      text,
      keyboard,
      isTitle ? `Bought & equipped ${item.name}!` : `Bought ${item.name}!`
    );
  } finally {
    activeLocks.delete(lockKey);
  }
});

// ==========================================
// 16. /guild — GROUP REDIRECT → DM CREATE · 10-MEMBER CAP · ROLES · TITLES
// ==========================================
bot.command('guild', async (ctx) => {
  if (isAnonymousGroupActor(ctx)) return;
  cleanupExpiredGuildInvites();

  const user = await getUser(ctx.from);
  const parts = ctx.message.text.trim().split(/\s+/);
  const sub = (parts[1] || '').toLowerCase();
  const isPrivate = ctx.chat.type === 'private';

  if (!isPrivate && (!sub || sub === 'panel' || sub === 'create')) {
    const botUsername = ctx.botInfo?.username;
    const kb = botUsername
      ? Markup.inlineKeyboard([
          [Markup.button.url(`✦ 🛡️ ${sc('go to anime chat bot')} ✦`, `https://t.me/${botUsername}?start=guild`)],
        ])
      : undefined;

    const sent = await ctx.reply(
      `『 🛡️ <b>${sb('GO TO ANIME CHAT BOT')}</b> 』\n` +
        `${TOP_DIV}\n` +
        `<i>Guild create & manage karne ke liye bot DM me redirect karein.</i>\n` +
        `▸ <b>${sc('dm create')}</b> › <code>/guild create Name</code> <i>($${fmt(CONFIG.GUILD_CREATE_COST)})</i>`,
      {
        parse_mode: 'HTML',
        reply_parameters: { message_id: ctx.message.message_id },
        ...(kb ? { reply_markup: kb.reply_markup } : {}),
      }
    );
    return trackBotMessage(sent);
  }

  if (sub === 'create') {
    const rawName = parts.slice(2).join(' ').replace(/\s+/g, ' ').trim();
    if (rawName.length < 2 || rawName.length > 15) {
      const sent = await ctx.reply('❌ Guild naam 2–15 characters ka hona chahiye. Example: <code>/guild create ShadowClan</code>', {
        parse_mode: 'HTML',
      });
      return trackBotMessage(sent);
    }
    if (user.guildId) {
      const sent = await ctx.reply('❌ Aap pehle se ek guild me hain. Pehle <code>/guild leave</code> karein.', {
        parse_mode: 'HTML',
      });
      return trackBotMessage(sent);
    }

    const existingName = await Guild.findOne({ name: new RegExp(`^${rawName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}$`, 'i') });
    if (existingName) {
      const sent = await ctx.reply('❌ Ye guild naam pehle se taken hai.');
      return trackBotMessage(sent);
    }

    const charged = await User.findOneAndUpdate(
      { telegramId: user.telegramId, guildId: null, balance: { $gte: CONFIG.GUILD_CREATE_COST } },
      { $inc: { balance: -CONFIG.GUILD_CREATE_COST } },
      { returnDocument: 'after' }
    );
    if (!charged) {
      const sent = await ctx.reply(
        `❌ Guild banane ke liye <code>$${fmt(CONFIG.GUILD_CREATE_COST)}</code> chahiye (Aapka balance: <code>$${fmt(user.balance)}</code>).`,
        { parse_mode: 'HTML' }
      );
      return trackBotMessage(sent);
    }

    const guild = await Guild.create({
      name: rawName,
      emoji: '🛡️',
      leaderId: user.telegramId,
      viceLeaderIds: [],
      ownedTitles: ['GT1'],
      guildTitleId: 'GT1',
      level: 1,
    });
    await User.updateOne({ telegramId: user.telegramId }, { $set: { guildId: guild._id } });

    const { text, keyboard } = await buildGuildPanelView(guild, user.telegramId);
    const sent = await ctx.reply(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup });
    return trackBotMessage(sent);
  }

  if (sub === 'invite') {
    if (!user.guildId) {
      const sent = await ctx.reply('❌ Aap kisi guild me nahi hain.');
      return trackBotMessage(sent);
    }
    const guild = await Guild.findById(user.guildId);
    if (!guild) {
      const sent = await ctx.reply('❌ Guild nahi mili.');
      return trackBotMessage(sent);
    }
    const isStaff =
      String(guild.leaderId) === user.telegramId ||
      (guild.viceLeaderIds || []).includes(user.telegramId);
    if (!isStaff) {
      const sent = await ctx.reply('❌ Sirf Leader ya Vice-Leader invite bhej sakte hain.');
      return trackBotMessage(sent);
    }

    const count = await User.countDocuments({ guildId: guild._id, ...EXCLUDED_USER_FILTER });
    if (count >= CONFIG.GUILD_MAX_MEMBERS) {
      const sent = await ctx.reply(`❌ Guild full hai (${CONFIG.GUILD_MAX_MEMBERS}/${CONFIG.GUILD_MAX_MEMBERS}).`);
      return trackBotMessage(sent);
    }

    let target = null;
    const arg = (parts[2] || '').trim();
    if (ctx.message.reply_to_message?.from && !ctx.message.reply_to_message.from.is_bot) {
      target = await getUser(ctx.message.reply_to_message.from);
    } else if (arg.startsWith('@')) {
      target = await User.findOne({ username: arg.slice(1).toLowerCase(), ...EXCLUDED_USER_FILTER });
    } else if (/^\d+$/.test(arg)) {
      target = await User.findOne({ telegramId: arg, ...EXCLUDED_USER_FILTER });
    }

    if (!target) {
      const sent = await ctx.reply('Format: <code>/guild invite @username</code> ya <code>/guild invite USER_ID</code> ya reply.', {
        parse_mode: 'HTML',
      });
      return trackBotMessage(sent);
    }
    if (target.telegramId === user.telegramId) {
      const sent = await ctx.reply('❌ Khud ko invite nahi kar sakte.');
      return trackBotMessage(sent);
    }
    if (target.guildId) {
      const sent = await ctx.reply('❌ Ye user pehle se kisi guild me hai.');
      return trackBotMessage(sent);
    }

    const invId = `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`;
    activeGuildInvites.set(invId, {
      id: invId,
      guildId: String(guild._id),
      guildName: guild.name,
      inviterId: user.telegramId,
      inviterName: user.name,
      targetId: target.telegramId,
      createdAt: Date.now(),
    });

    const kb = Markup.inlineKeyboard([
      [
        Markup.button.callback(`✦ ✓ ${sc('accept')} ✦`, `gld_inv_ok_${invId}`),
        Markup.button.callback(`✕ ${sc('decline')}`, `gld_inv_no_${invId}`),
      ],
    ]);

    const inviteText =
      `『 ✉️ <b>${sb('GUILD INVITE')}</b> 』\n` +
      `${TOP_DIV}\n` +
      `▸ <b>${sc('guild')}</b> › ${guild.emoji || '🛡️'} <b>${esc(guild.name)}</b>\n` +
      `▸ <b>${sc('invited by')}</b> › ${esc(user.name)}\n` +
      `▸ <b>${sc('slots')}</b> › <code>${count}/${CONFIG.GUILD_MAX_MEMBERS}</code>\n` +
      `${MID_DIV}\n` +
      `<i>${esc(target.name)} — join karne ke liye Accept dabayein (5m).</i>`;

    bot.telegram
      .sendMessage(target.telegramId, inviteText, { parse_mode: 'HTML', reply_markup: kb.reply_markup })
      .catch(() => {});

    const sent = await ctx.reply(`✅ Invite bhej diya gaya <b>${esc(target.name)}</b> ko!`, { parse_mode: 'HTML' });
    return trackBotMessage(sent);
  }

  if (sub === 'leave') {
    if (!user.guildId) {
      const sent = await ctx.reply('❌ Aap kisi guild me nahi hain.');
      return trackBotMessage(sent);
    }
    const guild = await Guild.findById(user.guildId);
    if (!guild) {
      await User.updateOne({ telegramId: user.telegramId }, { $set: { guildId: null } });
      return;
    }

    const members = await User.find({ guildId: guild._id, ...EXCLUDED_USER_FILTER }).lean();
    if (String(guild.leaderId) === user.telegramId) {
      const others = members.filter((m) => m.telegramId !== user.telegramId);
      if (others.length === 0) {
        await Guild.deleteOne({ _id: guild._id });
        await User.updateOne({ telegramId: user.telegramId }, { $set: { guildId: null } });
        const sent = await ctx.reply('🗑️ Aakhiri member ke jaane par guild disband ho gayi.');
        return trackBotMessage(sent);
      }
      const nextLeader =
        others.find((m) => (guild.viceLeaderIds || []).includes(m.telegramId)) || others[0];
      guild.leaderId = nextLeader.telegramId;
      guild.viceLeaderIds = (guild.viceLeaderIds || []).filter((id) => id !== nextLeader.telegramId);
      await guild.save();
    }

    await User.updateOne({ telegramId: user.telegramId }, { $set: { guildId: null } });
    const sent = await ctx.reply(`🚪 Aapne <b>${esc(guild.name)}</b> leave kar di.`, { parse_mode: 'HTML' });
    return trackBotMessage(sent);
  }

  if (sub === 'disband') {
    if (!user.guildId) {
      const sent = await ctx.reply('❌ Aap kisi guild me nahi hain.');
      return trackBotMessage(sent);
    }
    const guild = await Guild.findById(user.guildId);
    if (!guild || String(guild.leaderId) !== user.telegramId) {
      const sent = await ctx.reply('❌ Sirf Guild Leader hi guild disband kar sakta hai.');
      return trackBotMessage(sent);
    }
    await User.updateMany({ guildId: guild._id }, { $set: { guildId: null } });
    await Guild.deleteOne({ _id: guild._id });
    const sent = await ctx.reply(`🗑️ Guild <b>${esc(guild.name)}</b> disband ho gayi.`, { parse_mode: 'HTML' });
    return trackBotMessage(sent);
  }

  if (!user.guildId) {
    const sent = await ctx.reply(
      `『 🛡️ <b>${sb('GUILD SYSTEM')}</b> 』\n` +
        `${TOP_DIV}\n` +
        `<i>Aap abhi kisi guild me nahi hain.</i>\n` +
        `▸ <b>${sc('create')}</b> › <code>/guild create Name</code> <i>($${fmt(CONFIG.GUILD_CREATE_COST)})</i>\n` +
        `▸ <b>${sc('max members')}</b> › <code>${CONFIG.GUILD_MAX_MEMBERS}</code>`,
      { parse_mode: 'HTML' }
    );
    return trackBotMessage(sent);
  }

  const guild = await Guild.findById(user.guildId);
  if (!guild) {
    await User.updateOne({ telegramId: user.telegramId }, { $set: { guildId: null } });
    return;
  }

  const { text, keyboard } = await buildGuildPanelView(guild, user.telegramId);
  const sent = await ctx.reply(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup });
  return trackBotMessage(sent);
});

bot.action(/^gld_inv_no_([a-z0-9]+)$/, async (ctx) => {
  cleanupExpiredGuildInvites();
  const inv = activeGuildInvites.get(ctx.match[1]);
  if (!inv) return ctx.answerCbQuery('Invite expire ho chuka hai.', { show_alert: true });
  if (String(ctx.from.id) !== inv.targetId) {
    return ctx.answerCbQuery('Ye invite aapke liye nahi hai!', { show_alert: true });
  }
  activeGuildInvites.delete(inv.id);
  await ctx.answerCbQuery('Invite declined.');
  return ctx.editMessageText(`『 ✕ <b>${sb('INVITE DECLINED')}</b> 』`, { parse_mode: 'HTML' }).catch(() => {});
});

bot.action(/^gld_inv_ok_([a-z0-9]+)$/, async (ctx) => {
  cleanupExpiredGuildInvites();
  const inv = activeGuildInvites.get(ctx.match[1]);
  if (!inv) return ctx.answerCbQuery('Invite expire ho chuka hai.', { show_alert: true });
  if (String(ctx.from.id) !== inv.targetId) {
    return ctx.answerCbQuery('Ye invite aapke liye nahi hai!', { show_alert: true });
  }

  const guild = await Guild.findById(inv.guildId);
  if (!guild) {
    activeGuildInvites.delete(inv.id);
    return ctx.answerCbQuery('Guild exist nahi karti.', { show_alert: true });
  }

  const count = await User.countDocuments({ guildId: guild._id, ...EXCLUDED_USER_FILTER });
  if (count >= CONFIG.GUILD_MAX_MEMBERS) {
    activeGuildInvites.delete(inv.id);
    return ctx.answerCbQuery('Guild already 10/10 full hai!', { show_alert: true });
  }

  const joined = await User.findOneAndUpdate(
    { telegramId: inv.targetId, guildId: null },
    { $set: { guildId: guild._id } },
    { returnDocument: 'after' }
  );
  if (!joined) {
    activeGuildInvites.delete(inv.id);
    return ctx.answerCbQuery('Aap pehle se kisi guild me hain!', { show_alert: true });
  }

  activeGuildInvites.delete(inv.id);
  await ctx.answerCbQuery(`✅ Joined ${guild.name}!`, { show_alert: true });

  const { text, keyboard } = await buildGuildPanelView(guild, inv.targetId);
  return ctx.editMessageText(text, { parse_mode: 'HTML', reply_markup: keyboard.reply_markup }).catch(() => {});
});

bot.action(/^gld_panel_([a-f0-9]{24})$/, async (ctx) => {
  const guild = await Guild.findById(ctx.match[1]);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  const { text, keyboard } = await buildGuildPanelView(guild, ctx.from.id);
  await safeEdit(ctx, text, keyboard, 'Guild refreshed');
});

bot.action(/^gld_titles_([a-f0-9]{24})$/, async (ctx) => {
  const guild = await Guild.findById(ctx.match[1]);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  const members = await User.find({ guildId: guild._id, ...EXCLUDED_USER_FILTER }).lean();
  const totalMoney = members.reduce((sum, m) => sum + Number(m.balance || 0), 0);
  const { text, keyboard } = buildGuildTitlesView(guild, totalMoney, ctx.from.id);
  await safeEdit(ctx, text, keyboard, 'Guild Titles');
});

bot.action(/^gld_buytitle_([a-f0-9]{24})_(GT[1-4])$/, async (ctx) => {
  const [, guildId, titleId] = ctx.match;
  const uid = String(ctx.from.id);
  const guild = await Guild.findById(guildId);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  if (String(guild.leaderId) !== uid) {
    return ctx.answerCbQuery('Sirf Leader guild title buy kar sakta hai!', { show_alert: true });
  }

  const tObj = GUILD_TITLES.find((t) => t.id === titleId);
  if (!tObj) return ctx.answerCbQuery('Title nahi mila.', { show_alert: true });

  const ownedSet = getGuildOwnedTitles(guild);
  if (ownedSet.has(titleId)) {
    return ctx.answerCbQuery('Ye title already owned hai!', { show_alert: true });
  }

  if (tObj.price > 0) {
    const charged = await User.findOneAndUpdate(
      { telegramId: uid, balance: { $gte: tObj.price } },
      { $inc: { balance: -tObj.price } },
      { returnDocument: 'after' }
    );
    if (!charged) {
      return ctx.answerCbQuery(`Kam balance! $${fmt(tObj.price)} chahiye.`, { show_alert: true });
    }
    await GlobalState.updateOne({ _id: 'main' }, { $inc: { vault: tObj.price } }, { upsert: true });
  }

  ownedSet.add(titleId);
  guild.ownedTitles = [...ownedSet];
  guild.guildTitleId = titleId;
  await guild.save();

  const members = await User.find({ guildId: guild._id, ...EXCLUDED_USER_FILTER }).lean();
  const totalMoney = members.reduce((sum, m) => sum + Number(m.balance || 0), 0);
  const { text, keyboard } = buildGuildTitlesView(guild, totalMoney, uid);
  await safeEdit(ctx, text, keyboard, `Bought & equipped ${tObj.name}!`);
});

bot.action(/^gld_settitle_([a-f0-9]{24})_(GT[1-4])$/, async (ctx) => {
  const [, guildId, titleId] = ctx.match;
  const guild = await Guild.findById(guildId);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  if (String(guild.leaderId) !== String(ctx.from.id)) {
    return ctx.answerCbQuery('Sirf Leader guild title set kar sakta hai!', { show_alert: true });
  }
  const ownedSet = getGuildOwnedTitles(guild);
  const tObj = GUILD_TITLES.find((t) => t.id === titleId);
  if (!tObj || !ownedSet.has(titleId)) {
    return ctx.answerCbQuery('Pehle ye title buy karein!', { show_alert: true });
  }
  guild.guildTitleId = titleId;
  await guild.save();

  const members = await User.find({ guildId: guild._id, ...EXCLUDED_USER_FILTER }).lean();
  const totalMoney = members.reduce((sum, m) => sum + Number(m.balance || 0), 0);
  const { text, keyboard } = buildGuildTitlesView(guild, totalMoney, ctx.from.id);
  await safeEdit(ctx, text, keyboard, `Equipped ${tObj.name}!`);
});

bot.action(/^gld_roles_([a-f0-9]{24})_(\d+)$/, async (ctx) => {
  const [, guildId, rawPage] = ctx.match;
  const guild = await Guild.findById(guildId);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  if (String(guild.leaderId) !== String(ctx.from.id)) {
    return ctx.answerCbQuery('Sirf Leader roles manage kar sakta hai!', { show_alert: true });
  }
  const { text, keyboard } = await buildGuildRolesView(guild, Number(rawPage));
  await safeEdit(ctx, text, keyboard, 'Roles');
});

bot.action(/^gld_vice_([a-f0-9]{24})_(\d+)_(\d+)$/, async (ctx) => {
  const [, guildId, targetId, rawPage] = ctx.match;
  const guild = await Guild.findById(guildId);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  if (String(guild.leaderId) !== String(ctx.from.id)) {
    return ctx.answerCbQuery('Sirf Leader roles change kar sakta hai!', { show_alert: true });
  }
  const set = new Set(guild.viceLeaderIds || []);
  let toast = 'Promoted to Vice-Leader';
  if (set.has(targetId)) {
    set.delete(targetId);
    toast = 'Demoted to Member';
  } else {
    set.add(targetId);
  }
  guild.viceLeaderIds = [...set];
  await guild.save();
  const { text, keyboard } = await buildGuildRolesView(guild, Number(rawPage));
  await safeEdit(ctx, text, keyboard, toast);
});

bot.action(/^gld_lead_([a-f0-9]{24})_(\d+)$/, async (ctx) => {
  const [, guildId, targetId] = ctx.match;
  const guild = await Guild.findById(guildId);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  if (String(guild.leaderId) !== String(ctx.from.id)) {
    return ctx.answerCbQuery('Sirf current Leader ownership transfer kar sakta hai!', { show_alert: true });
  }
  guild.leaderId = targetId;
  guild.viceLeaderIds = (guild.viceLeaderIds || []).filter((id) => id !== targetId);
  await guild.save();
  const { text, keyboard } = await buildGuildPanelView(guild, ctx.from.id);
  await safeEdit(ctx, text, keyboard, 'New Leader assigned!');
});

bot.action(/^gld_kick_([a-f0-9]{24})_(\d+)_(\d+)$/, async (ctx) => {
  const [, guildId, targetId, rawPage] = ctx.match;
  const guild = await Guild.findById(guildId);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  if (String(guild.leaderId) !== String(ctx.from.id)) {
    return ctx.answerCbQuery('Sirf Leader kisi ko kick kar sakta hai!', { show_alert: true });
  }
  if (targetId === guild.leaderId) {
    return ctx.answerCbQuery('Leader ko kick nahi kar sakte.', { show_alert: true });
  }
  await User.updateOne({ telegramId: targetId, guildId: guild._id }, { $set: { guildId: null } });
  guild.viceLeaderIds = (guild.viceLeaderIds || []).filter((id) => id !== targetId);
  await guild.save();
  const { text, keyboard } = await buildGuildRolesView(guild, Number(rawPage));
  await safeEdit(ctx, text, keyboard, 'Member kicked!');
});

bot.action(/^gld_leave_([a-f0-9]{24})$/, async (ctx) => {
  const guild = await Guild.findById(ctx.match[1]);
  const uid = String(ctx.from.id);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  if (String(guild.leaderId) === uid) {
    return ctx.answerCbQuery('Leader pehle kisi aur ko Leader banayein ya Disband karein.', { show_alert: true });
  }
  await User.updateOne({ telegramId: uid, guildId: guild._id }, { $set: { guildId: null } });
  guild.viceLeaderIds = (guild.viceLeaderIds || []).filter((id) => id !== uid);
  await guild.save();
  touchCallbackMessage(ctx);
  await ctx.answerCbQuery('Guild left!', { show_alert: true });
  return ctx.editMessageText(`🚪 Aapne <b>${esc(guild.name)}</b> leave kar di.`, { parse_mode: 'HTML' }).catch(() => {});
});

bot.action(/^gld_disband_([a-f0-9]{24})$/, async (ctx) => {
  const guild = await Guild.findById(ctx.match[1]);
  if (!guild) return ctx.answerCbQuery('Guild nahi mili.', { show_alert: true });
  if (String(guild.leaderId) !== String(ctx.from.id)) {
    return ctx.answerCbQuery('Sirf Leader disband kar sakta hai!', { show_alert: true });
  }
  await User.updateMany({ guildId: guild._id }, { $set: { guildId: null } });
  await Guild.deleteOne({ _id: guild._id });
  touchCallbackMessage(ctx);
  await ctx.answerCbQuery('Guild disbanded!', { show_alert: true });
  return ctx.editMessageText(`🗑️ Guild <b>${esc(guild.name)}</b> disband ho gayi.`, { parse_mode: 'HTML' }).catch(() => {});
});

bot.action('gld_noop', (ctx) => ctx.answerCbQuery());

// ==========================================
// 17. /gift — OWNER-ONLY UNLIMITED $ GRANT (OPTION 2 UI)
// ==========================================
bot.command('gift', async (ctx) => {
  if (!isOwner(ctx.from.id)) return;

  const replyOpts = {
    parse_mode: 'HTML',
    reply_parameters: { message_id: ctx.message.message_id },
  };
  const parts = ctx.message.text.trim().split(/\s+/);

  let targetUser = null;
  let rawAmount = '';

  if (ctx.message.reply_to_message?.from) {
    if (ctx.message.reply_to_message.from.is_bot || String(ctx.message.reply_to_message.from.id) === ANON_GROUP_ID) {
      const sent = await ctx.reply('❌ Bot ya anonymous group ko gift nahi kar sakte.', replyOpts);
      return trackBotMessage(sent);
    }
    targetUser = await getUser(ctx.message.reply_to_message.from);
    rawAmount = parts[1] || '';
  } else if (parts[1] && parts[1].startsWith('@')) {
    const uname = parts[1].slice(1).toLowerCase();
    targetUser = await User.findOne({ username: uname, ...EXCLUDED_USER_FILTER });
    if (!targetUser) {
      const sent = await ctx.reply('❌ Ye user bot me registered nahi hai.', replyOpts);
      return trackBotMessage(sent);
    }
    rawAmount = parts[2] || '';
  } else if (parts[1] && /^\d+$/.test(parts[1]) && parts[2]) {
    if (parts[1] === ANON_GROUP_ID) {
      const sent = await ctx.reply('❌ Anonymous group ID ko gift nahi kar sakte.', replyOpts);
      return trackBotMessage(sent);
    }
    targetUser = await User.findOne({ telegramId: parts[1] });
    if (!targetUser) {
      const sent = await ctx.reply('❌ Ye Telegram ID bot me registered nahi hai.', replyOpts);
      return trackBotMessage(sent);
    }
    rawAmount = parts[2];
  } else {
    const sent = await ctx.reply(
      `『 ✦ 🎁 <b>${sb('OWNER GIFT')}</b> ✦ 』\n` +
        `${TOP_DIV}\n` +
        `▸ ${sc('reply')}: <code>/gift 50000</code>\n` +
        `▸ ${sc('user')}: <code>/gift @username 50000</code>\n` +
        `▸ ${sc('id')}: <code>/gift 123456789 50000</code>`,
      replyOpts
    );
    return trackBotMessage(sent);
  }

  if (!/^\d+$/.test(rawAmount)) {
    const sent = await ctx.reply('❌ Valid positive amount likhein.', replyOpts);
    return trackBotMessage(sent);
  }
  const amount = Number(rawAmount);
  if (!Number.isSafeInteger(amount) || amount <= 0) {
    const sent = await ctx.reply('❌ Amount 0 se bada hona chahiye.', replyOpts);
    return trackBotMessage(sent);
  }

  const updated = await User.findOneAndUpdate(
    { telegramId: targetUser.telegramId },
    { $inc: { balance: amount } },
    { returnDocument: 'after' }
  );

  const rName = esc(trimName(updated.name, 16));
  const ts = getTimestampIST();

  bot.telegram
    .sendMessage(
      updated.telegramId,
      `『 ✦ 🎁 <b>${sb('GIFT RECEIVED')}</b> ✦ 』\n` +
        `${TOP_DIV}\n` +
        `▸ <b>${sc('amount')}</b> › <b>+$${fmt(amount)}</b> · <i>Free (0%)</i>\n` +
        `▸ <b>${sc('new bal')}</b> › <b>$${fmt(updated.balance)}</b>\n` +
        `${MID_DIV}\n` +
        `<i>${ts} · Aniverse Arena</i>`,
      { parse_mode: 'HTML' }
    )
    .catch(() => {});

  const sent = await ctx.reply(
    `『 ✦ 🎁 <b>${sb('GIFT SENT')}</b> ✦ 』\n` +
      `${TOP_DIV}\n` +
      `▸ <b>${sc('recipient')}</b> › <b>${rName}</b> <code>(#${updated.telegramId})</code>\n` +
      `▸ <b>${sc('amount')}</b> › <b>+$${fmt(amount)}</b> · <i>Free (0%)</i>\n` +
      `▸ <b>${sc('new bal')}</b> › <b>$${fmt(updated.balance)}</b>\n` +
      `${MID_DIV}\n` +
      `<i>${ts} · Aniverse Arena</i>`,
    replyOpts
  );
  return trackBotMessage(sent);
});

// ==========================================
// REAL-TIME DAILY & WEEKLY MESSAGE COUNTER (+10 XP / 5 SEC)
// ==========================================
bot.on('text', async (ctx) => {
  const isGroup = ctx.chat.type === 'group' || ctx.chat.type === 'supergroup';
  if (!isGroup || ctx.message.text.startsWith('/') || isAnonymousGroupActor(ctx)) return;

  const userId = String(ctx.from.id);
  const now = Date.now();
  if (now - (msgCooldown.get(userId) || 0) < CONFIG.MSG_COOLDOWN_MS) return;
  msgCooldown.set(userId, now);

  const today = getTodayIST();
  const thisWeek = getWeekKeyIST();
  await getUser(ctx.from);
  await User.updateOne(
    { telegramId: userId, 'daily.date': today, 'weekly.weekKey': thisWeek },
    { $inc: { 'daily.msgs': 1, 'weekly.msgs': 1, xp: CONFIG.XP.MSG } }
  );
});

bot.catch((err) => {
  console.error('Bot Error:', err.message);
});

// ==========================================
// CONNECT MONGODB & LAUNCH BOT
// ==========================================
async function startBot() {
  try {
    await mongoose.connect(process.env.MONGO_URI);
    console.log('✅ MongoDB Real-Time Database Connected!');

    await User.deleteMany({
      $or: [{ telegramId: ANON_GROUP_ID }, { username: 'groupanonymousbot' }],
    }).catch(() => {});

    await bot.telegram
      .setMyCommands([
        { command: 'start', description: '🌌 ᴡᴇʟᴄᴏᴍᴇ' },
        { command: 'checkin', description: '🎁 ᴅᴀɪʟʏ ʙᴏɴᴜꜱ' },
        { command: 'rank', description: '👤 ᴘʀᴏꜰɪʟᴇ' },
        { command: 'leaderboard', description: '🏆 ᴛᴏᴘ ʀᴀɴᴋꜱ' },
        { command: 'dice', description: '🎲 ᴅɪᴄᴇ ʙᴇᴛ' },
        { command: 'jackpot', description: '🎰 ᴊᴀᴄᴋᴘᴏᴛ' },
        { command: 'quiz', description: '🧠 ᴀɴɪᴍᴇ ǫᴜɪᴢ' },
        { command: 'bid', description: '💣 ᴍɪɴᴇꜱ' },
        { command: 'attack', description: '⚔️ ᴀᴛᴛᴀᴄᴋ ᴜꜱᴇʀ' },
        { command: 'transfer', description: '💸 ꜱᴇɴᴅ ᴍᴏɴᴇʏ' },
        { command: 'guild', description: '🛡️ ɢᴜɪʟᴅ ʜᴜʙ' },
        { command: 'auction', description: '🏛 ᴀᴜᴄᴛɪᴏɴ' },
        { command: 'betcard', description: '🃏 ʙɪᴅ ᴄᴀʀᴅ' },
        { command: 'trade', description: '🛒 ᴄᴀʀᴅ ᴍᴀʀᴋᴇᴛ' },
        { command: 'guide', description: '📖 ɢᴜɪᴅᴇ' },
        { command: 'store', description: '🛍 ꜱᴛᴏʀᴇ' },
      ])
      .catch(() => {});

    setInterval(() => {
      cleanupExpiredDuels().catch(() => {});
      cleanupExpiredTransfers().catch(() => {});
      cleanupExpiredGuildInvites();
    }, 30000);

    console.log('🌌 Aniverse Arena Bot Live Ho Gaya!');
    bot.launch().catch((err) => {
      console.error('❌ Telegram Launch Failed:', err.message);
      process.exit(1);
    });
  } catch (err) {
    console.error('❌ MongoDB Connection Failed:', err.message);
    process.exit(1);
  }
}

startBot();

process.once('SIGINT', () => bot.stop('SIGINT'));
process.once('SIGTERM', () => bot.stop('SIGTERM'));
