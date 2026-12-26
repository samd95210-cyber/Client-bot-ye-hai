import { Check, Copy } from 'lucide-react';
import { useState } from 'react';

const STEPS = [
  {
    title: '01. Create and configure the bot with BotFather',
    description:
      'Open Telegram, message @BotFather, run /newbot, and copy your HTTP API token. Disable privacy mode (/setprivacy -> Disable) so /attack, /rank, and group XP message counting work without requiring replies.',
    code: `/newbot\n/setprivacy  # choose your bot -> Disable\n/setjoingroups  # choose your bot -> Enable`,
  },
  {
    title: '02. Create a Python 3.11+ virtual environment and install packages',
    description: 'Install only python-telegram-bot v21+, python-dotenv, and tzdata. SQLite 3 is built straight into Python — zero database server or extra driver required.',
    code: `python3 -m venv .venv\nsource .venv/bin/activate   # Windows: .venv\\Scripts\\activate\npip install --upgrade pip\npip install -r requirements.txt`,
  },
  {
    title: '03. Configure environment variables',
    description: 'Copy .env.bot.example to .env and enter your BotFather token, local SQLite file path, and comma-separated Telegram numeric owner IDs.',
    code: `cp .env.bot.example .env\n# Required:\nBOT_TOKEN=1234567890:AAH...\nDB_PATH=data/aniverse_arena.db\nOWNER_ID=123456789`,
  },
  {
    title: '04. Launch the bot',
    description: 'Start long polling. The SQLite 3 WAL schema (10 tables, foreign keys, CHECK constraints) is auto-created on first run. Owners can run /stats and /backup anytime.',
    code: `python3 aniverse_bot.py`,
  },
];

export function SetupGuide() {
  const [copiedIdx, setCopiedIdx] = useState<number | null>(null);

  async function copyBlock(text: string, idx: number) {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedIdx(idx);
      window.setTimeout(() => setCopiedIdx((cur) => (cur === idx ? null : cur)), 1600);
    } catch {
      setCopiedIdx(null);
    }
  }

  return (
    <div className="space-y-4 max-w-4xl">
      {STEPS.map((step, idx) => (
        <div key={step.title} className="rounded-lg border border-slate-800 bg-slate-900/60 p-5 space-y-3">
          <div className="space-y-1">
            <h3 className="text-sm font-semibold text-slate-100">{step.title}</h3>
            <p className="text-xs leading-relaxed text-slate-400">{step.description}</p>
          </div>
          <div className="relative rounded-md border border-slate-800 bg-[#0d1424] p-3.5 pr-20">
            <pre className="overflow-x-auto text-xs leading-relaxed font-mono text-slate-200">
              <code>{step.code}</code>
            </pre>
            <button
              type="button"
              onClick={() => copyBlock(step.code, idx)}
              className="absolute right-2.5 top-2.5 inline-flex items-center gap-1 rounded border border-slate-700 bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-slate-300 hover:bg-slate-800 transition-colors cursor-pointer"
            >
              {copiedIdx === idx ? <Check className="h-3 w-3 text-emerald-400" /> : <Copy className="h-3 w-3" />}
              <span>{copiedIdx === idx ? 'Copied' : 'Copy'}</span>
            </button>
          </div>
        </div>
      ))}
    </div>
  );
}
