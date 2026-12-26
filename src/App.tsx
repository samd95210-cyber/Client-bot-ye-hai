/**
 * @license
 * SPDX-License-Identifier: Apache-2.0
 */

import { Download } from 'lucide-react';
import { useMemo, useState } from 'react';
import botSource from '../aniverse_bot.py?raw';
import requirementsTxt from '../requirements.txt?raw';
import setupGuideMd from '../BOT_SETUP_GUIDE.md?raw';
import { BOT_ENV_TEMPLATE } from './botData';
import { BotSimulator } from './components/BotSimulator';
import { CodeViewer, StudioFile } from './components/CodeViewer';
import { CommandExplorer } from './components/CommandExplorer';
import { SetupGuide } from './components/SetupGuide';

type ActiveTab = 'code' | 'commands' | 'simulator' | 'setup';

const NAV_ITEMS: Array<{ id: ActiveTab; label: string }> = [
  { id: 'code', label: 'Code' },
  { id: 'commands', label: 'Commands' },
  { id: 'simulator', label: 'Simulator' },
  { id: 'setup', label: 'Setup' },
];

export default function App() {
  const [tab, setTab] = useState<ActiveTab>('code');

  const files = useMemo<StudioFile[]>(
    () => [
      { id: 'bot', filename: 'aniverse_bot.py', label: 'Python Bot', language: 'Python 3.11+', content: botSource },
      { id: 'req', filename: 'requirements.txt', label: 'Dependencies', language: 'pip', content: requirementsTxt },
      { id: 'env', filename: '.env.bot.example', label: 'Env Template', language: 'dotenv', content: BOT_ENV_TEMPLATE },
      { id: 'guide', filename: 'BOT_SETUP_GUIDE.md', label: 'Setup Guide', language: 'Markdown', content: setupGuideMd },
    ],
    []
  );

  function downloadFile(file: StudioFile) {
    const blob = new Blob([file.content], { type: 'text/plain;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    link.href = url;
    link.download = file.filename;
    document.body.appendChild(link);
    link.click();
    link.remove();
    URL.revokeObjectURL(url);
  }

  return (
    <div className="min-h-screen bg-[#0B1120] text-slate-100">
      <header className="sticky top-0 z-20 border-b border-slate-800 bg-[#0B1120]/95 backdrop-blur">
        <div className="mx-auto flex max-w-6xl items-center justify-between gap-8 px-6 py-4">
          <button
            type="button"
            onClick={() => setTab('code')}
            className="text-base font-bold tracking-tight text-white whitespace-nowrap shrink-0 cursor-pointer"
          >
            Aniverse Bot Studio
          </button>

          <nav aria-label="Primary navigation" className="hidden md:flex items-center gap-6 text-sm font-medium">
            {NAV_ITEMS.map((item) => (
              <button
                key={item.id}
                type="button"
                onClick={() => setTab(item.id)}
                className={`whitespace-nowrap shrink-0 border-b-2 pb-0.5 transition-colors cursor-pointer ${
                  tab === item.id
                    ? 'border-sky-400 text-white'
                    : 'border-transparent text-slate-400 hover:text-slate-100'
                }`}
              >
                {item.label}
              </button>
            ))}
          </nav>

          <button
            type="button"
            onClick={() => downloadFile(files[0])}
            className="inline-flex items-center gap-2 rounded-md bg-sky-500 px-4 py-2 text-xs font-semibold text-slate-950 hover:bg-sky-400 transition-colors whitespace-nowrap shrink-0 cursor-pointer"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Download bot.py</span>
          </button>
        </div>
      </header>

      <main className="mx-auto max-w-6xl space-y-8 px-6 py-8">
        <section className="space-y-2">
          <h1 className="text-3xl font-bold tracking-tight text-white [text-wrap:balance]">
            Aniverse Arena rebuilt on async Python 3.11 &amp; SQLite 3
          </h1>
          <p className="max-w-3xl text-sm leading-relaxed text-slate-400">
            Single-file Telegram bot powered by python-telegram-bot v21+ and stdlib SQLite 3 (WAL mode, ACID
            transactions, foreign keys, and zero external database server) with 21 commands, streak rewards, and a
            verified transaction ledger.
          </p>
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 pt-1 text-xs text-slate-500 tabular-nums">
            <span>python-telegram-bot v21+</span>
            <span aria-hidden="true">·</span>
            <span>SQLite 3 (WAL + ACID)</span>
            <span aria-hidden="true">·</span>
            <span>21 commands + aliases</span>
            <span aria-hidden="true">·</span>
            <span>10 relational tables</span>
            <span aria-hidden="true">·</span>
            <span>30 quiz questions</span>
            <span aria-hidden="true">·</span>
            <span>10 store titles</span>
          </div>
        </section>

        <nav aria-label="Section tabs" className="flex md:hidden items-center gap-1 rounded-lg border border-slate-800 bg-slate-900 p-1">
          {NAV_ITEMS.map((item) => (
            <button
              key={item.id}
              type="button"
              onClick={() => setTab(item.id)}
              className={`flex-1 rounded-md px-2 py-1.5 text-xs font-medium whitespace-nowrap cursor-pointer ${
                tab === item.id ? 'bg-slate-800 text-white' : 'text-slate-400'
              }`}
            >
              {item.label}
            </button>
          ))}
        </nav>

        {tab === 'code' && <CodeViewer files={files} onDownload={downloadFile} />}
        {tab === 'commands' && <CommandExplorer />}
        {tab === 'simulator' && <BotSimulator />}
        {tab === 'setup' && <SetupGuide />}
      </main>
    </div>
  );
}
