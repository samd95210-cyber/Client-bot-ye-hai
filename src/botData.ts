export interface CommandSpec {
  command: string;
  syntax: string;
  category: 'Core' | 'Games' | 'Economy' | 'Social' | 'Owner';
  summary: string;
  limit: string;
  autoDelete: string;
}

export const BOT_COMMANDS: CommandSpec[] = [
  {
    command: '/start',
    syntax: '/start [guild]',
    category: 'Core',
    summary: 'Live dashboard with level, balance, global rank, quick actions, and DM guild deep link.',
    limit: 'Unlimited',
    autoDelete: '30s idle',
  },
  {
    command: '/rank',
    syntax: '/rank [@user | id | reply]',
    category: 'Core',
    summary: 'Telegram profile photo card with equipped title, win rates, XP progress bar, and msg ranks.',
    limit: 'Unlimited',
    autoDelete: '30s idle',
  },
  {
    command: '/leaderboard',
    syntax: '/leaderboard [1|2|3|rich|guild|level]',
    category: 'Core',
    summary: 'Three-page global ranking: Richest players, Guild combined wealth via MongoDB lookup, and Level/XP.',
    limit: 'Unlimited',
    autoDelete: '30s idle',
  },
  {
    command: '/guide',
    syntax: '/guide [1|2|3|4]',
    category: 'Core',
    summary: 'Four-page interactive guide covering quick start, games, PvP/guilds, and XP reset rules.',
    limit: 'Unlimited',
    autoDelete: '30s idle',
  },
  {
    command: '/checkin',
    syntax: '/checkin',
    category: 'Economy',
    summary: 'Daily $1,000 bonus and +50 XP with atomic IST midnight rollover protection.',
    limit: '1 / day (IST)',
    autoDelete: '30s idle',
  },
  {
    command: '/dice',
    syntax: '/dice <amount>',
    category: 'Games',
    summary: 'Native Telegram dice multiplier (1x–6x payout), min bet $1,000, +20/+40 XP.',
    limit: '20 / day (IST)',
    autoDelete: 'Persistent',
  },
  {
    command: '/jackpot',
    syntax: '/jackpot',
    category: 'Games',
    summary: 'Animated 3-reel anime slot across 8 icons. 3/3 pays $50,000; 2/3 pays $20,000.',
    limit: '10 / day (IST)',
    autoDelete: 'Persistent',
  },
  {
    command: '/quiz',
    syntax: '/quiz <easy|medium|hard> <amount>',
    category: 'Games',
    summary: '30 Hinglish anime trivia questions. Payout multipliers: Easy 2x, Medium 3x, Hard 4x.',
    limit: '10 / day (IST)',
    autoDelete: 'Persistent',
  },
  {
    command: '/bid',
    syntax: '/bid <amount> <easy|medium|hard>',
    category: 'Games',
    summary: '3x3 Mines Arena with 1/2/3 bombs, escalating step multipliers (+0.3x/+0.6x/+1.0x), and instant cashout.',
    limit: '$1k–$100k bet',
    autoDelete: 'Persistent',
  },
  {
    command: '/attack',
    syntax: '/attack @user [min_bet]',
    category: 'Games',
    summary: '5-round PvP dice duel with overtime tie-breaker. Winner steals 25%; decline incurs 5% vault penalty.',
    limit: '10 / day (IST)',
    autoDelete: 'Persistent',
  },
  {
    command: '/transfer',
    syntax: '/transfer @user <amount>',
    category: 'Economy',
    summary: 'Unlimited peer-to-peer transfers (min $1) with 2-minute confirmation ticket, 5% vault tax, and DM receipt.',
    limit: 'Unlimited',
    autoDelete: '30s idle',
  },
  {
    command: '/store',
    syntax: '/store',
    category: 'Economy',
    summary: 'Four categories including 10 prestige anime titles (auto-equipped), artifacts, auras, and passes.',
    limit: 'Unlimited',
    autoDelete: '30s idle',
  },
  {
    command: '/guild',
    syntax: '/guild [create|invite|leave|disband]',
    category: 'Social',
    summary: 'DM-managed guilds up to 10 members, role promotion/demotion, ownership transfer, and 4 guild titles.',
    limit: '10 members',
    autoDelete: '30s idle',
  },
  {
    command: '/auction',
    syntax: '/auction',
    category: 'Economy',
    summary: 'Card auction hub card (Coming Soon) linking players to Store and Profile.',
    limit: 'Coming Soon',
    autoDelete: '30s idle',
  },
  {
    command: '/betcard',
    syntax: '/betcard',
    category: 'Economy',
    summary: 'Auction bidding shortcut card (Coming Soon).',
    limit: 'Coming Soon',
    autoDelete: '30s idle',
  },
  {
    command: '/trade',
    syntax: '/trade',
    category: 'Economy',
    summary: 'Player-to-player card market card (Coming Soon).',
    limit: 'Coming Soon',
    autoDelete: '30s idle',
  },
  {
    command: '/gift',
    syntax: '/gift <@user|id|reply> <amount>',
    category: 'Owner',
    summary: 'Owner-only 0% tax balance grant gated by OWNER_ID env var with instant DM receipt.',
    limit: 'Owner only',
    autoDelete: '30s idle',
  },
];

export const UPGRADE_NOTES: Array<{ title: string; detail: string }> = [
  {
    title: 'True HTML escaping',
    detail: 'Fixed the original no-op esc() regex bug using Python html.escape() to prevent parse crashes and markup injection.',
  },
  {
    title: 'Non-blocking async stack',
    detail: 'Migrated from Telegraf and Mongoose to python-telegram-bot v21+ with Motor async MongoDB and concurrent updates.',
  },
  {
    title: 'Date-guarded atomic quotas',
    detail: 'Added daily.date predicates directly into Dice, Jackpot, Quiz, Check-in, and Attack atomic find_one_and_update filters.',
  },
  {
    title: 'Guild title race protection',
    detail: 'Upgraded guild title purchases to atomic $addToSet guards with automatic balance refunds on concurrent conflicts.',
  },
  {
    title: 'Sliding-window rate limiter',
    detail: 'Added per-user command cooldown enforcement (COMMAND_COOLDOWN_SEC) alongside the 5s group XP cooldown.',
  },
  {
    title: 'RetryAfter & clean shutdown',
    detail: 'Wrapped Telegram sends/edits in retry helpers, registered a global error handler, and cleanly cancel auto-delete tasks on exit.',
  },
];

export const SIM_JACKPOT_ICONS = ['👒', '🍥', '🐉', '👁️', '⚔️', '🔥', '👑', '⚡'] as const;

export const SIM_QUIZ_SAMPLE = [
  {
    mode: 'easy' as const,
    q: 'Naruto Uzumaki ka favorite food kya hai?',
    o: ['Sushi', 'Ramen', 'Burger', 'Curry'],
    a: 1,
    mult: 2,
  },
  {
    mode: 'medium' as const,
    q: 'Jujutsu Kaisen me Sukuna ke Domain Expansion ka naam kya hai?',
    o: ['Unlimited Void', 'Malevolent Shrine', 'Coffin of the Iron Mountain', 'Chimera Shadow Garden'],
    a: 1,
    mult: 3,
  },
  {
    mode: 'hard' as const,
    q: 'One Piece me Trafalgar Law ki submarine ka naam kya hai?',
    o: ['Thousand Sunny', 'Polar Tang', 'Oro Jackson', 'Red Force'],
    a: 1,
    mult: 4,
  },
];

export const SIM_TITLES = [
  { id: 'T01', name: 'Pirate King', emoji: '🏴‍☠️', price: 1000000 },
  { id: 'T02', name: 'Dragon Lord', emoji: '🐉', price: 1500000 },
  { id: 'T03', name: 'Demon Slayer', emoji: '⚔️', price: 2500000 },
  { id: 'T04', name: 'Soul Reaper', emoji: '🗡️', price: 4000000 },
  { id: 'T05', name: 'Saiyan God', emoji: '🔥', price: 6500000 },
  { id: 'T06', name: 'Hashira', emoji: '🌬️', price: 10000000 },
  { id: 'T07', name: 'Hokage', emoji: '🧥', price: 16000000 },
  { id: 'T08', name: 'Celestial God', emoji: '✨', price: 25000000 },
  { id: 'T09', name: 'Shadow Monarch', emoji: '🌑', price: 35000000 },
  { id: 'T10', name: 'King of Curses', emoji: '👑', price: 50000000 },
];

export function calcLevel(totalXp: number) {
  let level = 1;
  let needed = 100;
  let rem = Math.max(0, totalXp);
  while (rem >= needed) {
    rem -= needed;
    level += 1;
    needed *= 2;
  }
  return { level, current: rem, needed };
}

export const BOT_ENV_TEMPLATE = `# Telegram Bot Token from @BotFather (required)
BOT_TOKEN=1234567890:AAHxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx

# MongoDB Atlas or local connection string (required)
MONGO_URI=mongodb+srv://username:password@cluster.mongodb.net/aniverse_arena?retryWrites=true&w=majority

# Optional explicit database name (defaults to URI path or "aniverse_arena")
MONGO_DB_NAME=aniverse_arena

# Comma-separated Telegram numeric user IDs allowed to use /gift (optional)
OWNER_ID=123456789

# Logging level: DEBUG, INFO, WARNING, ERROR
LOG_LEVEL=INFO

# Per-user command rate limit in seconds (prevents spam floods)
COMMAND_COOLDOWN_SEC=1.0
`;

