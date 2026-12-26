import { RotateCcw } from 'lucide-react';
import { useState } from 'react';
import { calcLevel, SIM_JACKPOT_ICONS, SIM_QUIZ_SAMPLE, SIM_TITLES } from '../botData';

interface MineSession {
  active: boolean;
  bet: number;
  bombs: number[];
  opened: number[];
  stepMult: number;
  label: string;
}

interface QuizSession {
  q: string;
  o: string[];
  a: number;
  mult: number;
  bet: number;
  mode: string;
  answered: boolean;
}

interface LogEntry {
  id: number;
  command: string;
  body: string;
  tone?: 'normal' | 'win' | 'loss';
}

export function BotSimulator() {
  const [balance, setBalance] = useState(5000);
  const [xp, setXp] = useState(140);
  const [checkedIn, setCheckedIn] = useState(false);
  const [wins, setWins] = useState(0);
  const [losses, setLosses] = useState(0);
  const [ownedTitles, setOwnedTitles] = useState<string[]>([]);
  const [equippedTitle, setEquippedTitle] = useState<string>('');
  const [mine, setMine] = useState<MineSession | null>(null);
  const [quiz, setQuiz] = useState<QuizSession | null>(null);
  const [logs, setLogs] = useState<LogEntry[]>([
    {
      id: 1,
      command: '/start',
      body: 'Welcome to Aniverse Arena simulator. Use the command buttons to preview balance, XP, Mines, Quiz, Jackpot, Dice, and Store behavior.',
      tone: 'normal',
    },
  ]);

  const lv = calcLevel(xp);
  const activeTitleObj = SIM_TITLES.find((t) => t.id === equippedTitle);

  function pushLog(command: string, body: string, tone: LogEntry['tone'] = 'normal') {
    setLogs((prev) => [{ id: Date.now() + Math.random(), command, body, tone }, ...prev].slice(0, 12));
  }

  function handleCheckin() {
    if (checkedIn) {
      pushLog('/checkin', 'Already claimed today. Next claim resets at 12:00 AM IST.', 'normal');
      return;
    }
    setCheckedIn(true);
    setBalance((b) => b + 1000);
    setXp((x) => x + 50);
    pushLog('/checkin', 'Claimed daily bonus: +$1,000 and +50 XP.', 'win');
  }

  function handleDice() {
    const bet = 1000;
    if (balance < bet) {
      pushLog('/dice 1000', `Low balance ($${balance.toLocaleString()}). Need $1,000.`, 'loss');
      return;
    }
    const rolled = Math.floor(Math.random() * 6) + 1;
    const payout = bet * rolled;
    setBalance((b) => b - bet + payout);
    setXp((x) => x + (rolled > 1 ? 40 : 20));
    if (rolled > 1) setWins((w) => w + 1);
    pushLog(
      '/dice 1000',
      `Rolled ${rolled}. Payout ${rolled}x = $${payout.toLocaleString()} (${rolled > 1 ? '+40 XP' : '+20 XP'}).`,
      rolled > 1 ? 'win' : 'normal'
    );
  }

  function handleJackpot() {
    const pick = () => Math.floor(Math.random() * SIM_JACKPOT_ICONS.length);
    const [a, b, c] = [pick(), pick(), pick()];
    const reels = `${SIM_JACKPOT_ICONS[a]} | ${SIM_JACKPOT_ICONS[b]} | ${SIM_JACKPOT_ICONS[c]}`;
    if (a === b && b === c) {
      setBalance((bal) => bal + 50000);
      setXp((x) => x + 40);
      setWins((w) => w + 1);
      pushLog('/jackpot', `${reels} — Mega Jackpot (3/3 match): +$50,000 and +40 XP.`, 'win');
    } else if (a === b || b === c || a === c) {
      setBalance((bal) => bal + 20000);
      setXp((x) => x + 40);
      setWins((w) => w + 1);
      pushLog('/jackpot', `${reels} — Double Match (2/3 match): +$20,000 and +40 XP.`, 'win');
    } else {
      setXp((x) => x + 20);
      setLosses((l) => l + 1);
      pushLog('/jackpot', `${reels} — No match. +20 XP awarded.`, 'loss');
    }
  }

  function startQuiz() {
    const bet = 1000;
    if (balance < bet) {
      pushLog('/quiz', 'Need at least $1,000 to start a quiz round.', 'loss');
      return;
    }
    const item = SIM_QUIZ_SAMPLE[Math.floor(Math.random() * SIM_QUIZ_SAMPLE.length)];
    setBalance((b) => b - bet);
    setQuiz({ ...item, bet, answered: false });
    pushLog(`/quiz ${item.mode} ${bet}`, `Question started (${item.mult}x payout). Pick A–D on the right.`);
  }

  function answerQuiz(idx: number) {
    if (!quiz || quiz.answered) return;
    const correct = idx === quiz.a;
    setQuiz({ ...quiz, answered: true });
    if (correct) {
      const payout = quiz.bet * quiz.mult;
      setBalance((b) => b + payout);
      setXp((x) => x + 40);
      setWins((w) => w + 1);
      pushLog('/quiz answer', `Correct (${quiz.o[quiz.a]}). Won $${payout.toLocaleString()} and +40 XP.`, 'win');
    } else {
      setXp((x) => x + 20);
      setLosses((l) => l + 1);
      pushLog('/quiz answer', `Wrong. Correct answer: ${quiz.o[quiz.a]}. Lost $${quiz.bet.toLocaleString()} (+20 XP).`, 'loss');
    }
  }

  function startMines() {
    const bet = 1000;
    if (balance < bet) {
      pushLog('/bid 1000 medium', 'Need at least $1,000 to start Mines Arena.', 'loss');
      return;
    }
    const bombs: number[] = [];
    while (bombs.length < 2) {
      const pos = Math.floor(Math.random() * 9);
      if (!bombs.includes(pos)) bombs.push(pos);
    }
    setBalance((b) => b - bet);
    setMine({ active: true, bet, bombs, opened: [], stepMult: 0.6, label: 'MEDIUM' });
    pushLog('/bid 1000 medium', 'Mines board started: 2 bombs, 7 safe tiles, +0.6x per gem.');
  }

  function clickMineCell(idx: number) {
    if (!mine || !mine.active || mine.opened.includes(idx)) return;
    if (mine.bombs.includes(idx)) {
      setMine({ ...mine, active: false });
      setXp((x) => x + 20);
      setLosses((l) => l + 1);
      pushLog('/bid', `Hit a bomb on tile ${idx + 1}. Lost $${mine.bet.toLocaleString()} (+20 XP).`, 'loss');
      return;
    }
    const nextOpened = [...mine.opened, idx];
    if (nextOpened.length === 9 - mine.bombs.length) {
      const payout = Math.floor(mine.bet * Number((nextOpened.length * mine.stepMult).toFixed(1)));
      setMine({ ...mine, opened: nextOpened, active: false });
      setBalance((b) => b + payout);
      setXp((x) => x + 40);
      setWins((w) => w + 1);
      pushLog('/bid', `Perfect clear. Auto cashout +$${payout.toLocaleString()} (+40 XP).`, 'win');
      return;
    }
    setMine({ ...mine, opened: nextOpened });
  }

  function cashoutMines() {
    if (!mine || !mine.active || mine.opened.length === 0) return;
    const mult = Number((mine.opened.length * mine.stepMult).toFixed(1));
    const payout = Math.floor(mine.bet * mult);
    setMine({ ...mine, active: false });
    setBalance((b) => b + payout);
    setXp((x) => x + 40);
    setWins((w) => w + 1);
    pushLog('/bid cashout', `Cashed out at ${mult.toFixed(1)}x for $${payout.toLocaleString()} (+40 XP).`, 'win');
  }

  function buyOrEquipTitle(id: string) {
    const title = SIM_TITLES.find((t) => t.id === id);
    if (!title) return;
    if (ownedTitles.includes(id)) {
      setEquippedTitle(id);
      pushLog('/store equip', `Equipped ${title.emoji} ${title.name}.`, 'win');
      return;
    }
    if (balance < title.price) {
      pushLog('/store buy', `Need $${title.price.toLocaleString()} for ${title.name}.`, 'loss');
      return;
    }
    setBalance((b) => b - title.price);
    setOwnedTitles((prev) => [...prev, id]);
    setEquippedTitle(id);
    pushLog('/store buy', `Purchased and equipped ${title.emoji} ${title.name}.`, 'win');
  }

  function resetSim() {
    setBalance(5000);
    setXp(140);
    setCheckedIn(false);
    setWins(0);
    setLosses(0);
    setOwnedTitles([]);
    setEquippedTitle('');
    setMine(null);
    setQuiz(null);
    setLogs([{ id: Date.now(), command: '/reset', body: 'Simulator state reset to $5,000 and 140 XP.', tone: 'normal' }]);
  }

  const mineMult = mine ? Number((mine.opened.length * mine.stepMult).toFixed(1)) : 0;
  const minePayout = mine ? Math.floor(mine.bet * mineMult) : 0;

  return (
    <div className="space-y-6">
      <div className="grid grid-cols-2 gap-4 md:grid-cols-4">
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4">
          <div className="text-xs text-slate-400">Balance</div>
          <div className="mt-1 font-mono text-xl font-semibold text-slate-100 tabular-nums">
            ${balance.toLocaleString()}
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4">
          <div className="text-xs text-slate-400">Level &amp; XP</div>
          <div className="mt-1 font-mono text-xl font-semibold text-slate-100 tabular-nums">
            Lv.{lv.level}{' '}
            <span className="text-xs font-normal text-slate-400">
              {lv.current}/{lv.needed}
            </span>
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4">
          <div className="text-xs text-slate-400">Record</div>
          <div className="mt-1 font-mono text-xl font-semibold text-slate-100 tabular-nums">
            {wins}W / {losses}L
          </div>
        </div>
        <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4">
          <div className="text-xs text-slate-400">Equipped Title</div>
          <div className="mt-1 truncate text-base font-semibold text-slate-100">
            {activeTitleObj ? `${activeTitleObj.emoji} ${activeTitleObj.name}` : 'None'}
          </div>
        </div>
      </div>

      <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
        <div className="space-y-4 lg:col-span-5">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              onClick={handleCheckin}
              className="rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-100 hover:bg-slate-800 transition-colors cursor-pointer"
            >
              /checkin
            </button>
            <button
              type="button"
              onClick={handleDice}
              className="rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-100 hover:bg-slate-800 transition-colors cursor-pointer"
            >
              /dice 1000
            </button>
            <button
              type="button"
              onClick={handleJackpot}
              className="rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-100 hover:bg-slate-800 transition-colors cursor-pointer"
            >
              /jackpot
            </button>
            <button
              type="button"
              onClick={startQuiz}
              className="rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-100 hover:bg-slate-800 transition-colors cursor-pointer"
            >
              /quiz
            </button>
            <button
              type="button"
              onClick={startMines}
              className="rounded-md border border-slate-700 bg-slate-900 px-3 py-2 text-xs font-medium text-slate-100 hover:bg-slate-800 transition-colors cursor-pointer"
            >
              /bid 1000 medium
            </button>
            <button
              type="button"
              onClick={resetSim}
              className="inline-flex items-center gap-1.5 rounded-md border border-slate-800 bg-transparent px-3 py-2 text-xs font-medium text-slate-400 hover:text-slate-200 transition-colors cursor-pointer"
            >
              <RotateCcw className="h-3.5 w-3.5" />
              <span>Reset</span>
            </button>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-900/60">
            <div className="border-b border-slate-800 px-4 py-2.5 text-xs font-medium text-slate-400">
              Activity log
            </div>
            <div className="divide-y divide-slate-800/70 max-h-[380px] overflow-auto">
              {logs.map((entry) => (
                <div key={entry.id} className="px-4 py-3 text-xs leading-relaxed">
                  <div className="font-mono text-sky-400">{entry.command}</div>
                  <div
                    className={
                      entry.tone === 'win'
                        ? 'text-emerald-300 mt-0.5'
                        : entry.tone === 'loss'
                          ? 'text-rose-300 mt-0.5'
                          : 'text-slate-300 mt-0.5'
                    }
                  >
                    {entry.body}
                  </div>
                </div>
              ))}
            </div>
          </div>
        </div>

        <div className="grid grid-cols-1 gap-4 lg:col-span-7">
          <div className="grid grid-cols-1 gap-4 md:grid-cols-2">
            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4 space-y-3">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-slate-100">Mines Arena (3x3)</span>
                <span className="font-mono text-slate-400 tabular-nums">
                  {mine ? `${mineMult.toFixed(1)}x · $${minePayout.toLocaleString()}` : 'Idle'}
                </span>
              </div>
              {mine ? (
                <>
                  <div className="grid grid-cols-3 gap-2">
                    {Array.from({ length: 9 }, (_, idx) => {
                      const opened = mine.opened.includes(idx);
                      const isBomb = !mine.active && mine.bombs.includes(idx);
                      return (
                        <button
                          key={idx}
                          type="button"
                          onClick={() => clickMineCell(idx)}
                          disabled={!mine.active || opened}
                          className={`h-12 rounded-md border text-base font-medium transition-colors cursor-pointer disabled:cursor-default ${
                            opened
                              ? 'border-emerald-500/40 bg-emerald-500/15'
                              : isBomb
                                ? 'border-rose-500/40 bg-rose-500/15'
                                : 'border-slate-700 bg-slate-800 hover:bg-slate-700'
                          }`}
                        >
                          {opened ? '💎' : isBomb ? '💥' : '⬜'}
                        </button>
                      );
                    })}
                  </div>
                  <button
                    type="button"
                    disabled={!mine.active || mine.opened.length === 0}
                    onClick={cashoutMines}
                    className="w-full rounded-md bg-sky-500 px-3 py-2 text-xs font-semibold text-slate-950 hover:bg-sky-400 disabled:bg-slate-800 disabled:text-slate-500 transition-colors cursor-pointer disabled:cursor-not-allowed"
                  >
                    Cashout ${minePayout.toLocaleString()}
                  </button>
                </>
              ) : (
                <div className="py-10 text-center text-xs text-slate-400">
                  Run <span className="font-mono text-slate-200">/bid 1000 medium</span> to launch a board.
                </div>
              )}
            </div>

            <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4 space-y-3">
              <div className="flex items-center justify-between text-xs">
                <span className="font-semibold text-slate-100">Anime Quiz</span>
                <span className="font-mono text-slate-400">
                  {quiz ? `${quiz.mode} · ${quiz.mult}x` : 'Idle'}
                </span>
              </div>
              {quiz ? (
                <div className="space-y-2">
                  <p className="text-xs leading-relaxed text-slate-200">{quiz.q}</p>
                  <div className="grid grid-cols-1 gap-1.5">
                    {quiz.o.map((opt, idx) => (
                      <button
                        key={opt}
                        type="button"
                        disabled={quiz.answered}
                        onClick={() => answerQuiz(idx)}
                        className="rounded-md border border-slate-700 bg-slate-800 px-3 py-2 text-left text-xs text-slate-200 hover:bg-slate-700 disabled:opacity-60 transition-colors cursor-pointer disabled:cursor-default"
                      >
                        <span className="font-mono text-slate-400 mr-2">{['A', 'B', 'C', 'D'][idx]}.</span>
                        {opt}
                      </button>
                    ))}
                  </div>
                </div>
              ) : (
                <div className="py-10 text-center text-xs text-slate-400">
                  Run <span className="font-mono text-slate-200">/quiz</span> to test a trivia question.
                </div>
              )}
            </div>
          </div>

          <div className="rounded-lg border border-slate-800 bg-slate-900/60 p-4 space-y-3">
            <div className="flex items-center justify-between">
              <span className="text-xs font-semibold text-slate-100">Store titles preview</span>
              <span className="text-xs text-slate-400 tabular-nums">
                {ownedTitles.length}/{SIM_TITLES.length} owned
              </span>
            </div>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
              {SIM_TITLES.slice(0, 6).map((t) => {
                const owned = ownedTitles.includes(t.id);
                const eq = equippedTitle === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => buyOrEquipTitle(t.id)}
                    className="flex items-center justify-between rounded-md border border-slate-800 bg-slate-900 px-3 py-2 text-left text-xs hover:border-slate-600 transition-colors cursor-pointer"
                  >
                    <span className="truncate text-slate-200">
                      {t.emoji} {t.name}
                    </span>
                    <span className="ml-2 shrink-0 font-mono text-slate-400 tabular-nums">
                      {eq ? 'Equipped' : owned ? 'Equip' : `$${t.price.toLocaleString()}`}
                    </span>
                  </button>
                );
              })}
            </div>
          </div>
        </div>
      </div>
    </div>
  );
}
