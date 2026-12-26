import { Search } from 'lucide-react';
import { useMemo, useState } from 'react';
import { BOT_COMMANDS, CommandSpec, UPGRADE_NOTES } from '../botData';

const CATEGORIES: Array<'All' | CommandSpec['category']> = ['All', 'Core', 'Games', 'Economy', 'Social', 'Owner'];

export function CommandExplorer() {
  const [category, setCategory] = useState<'All' | CommandSpec['category']>('All');
  const [query, setQuery] = useState('');

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return BOT_COMMANDS.filter((item) => {
      if (category !== 'All' && item.category !== category) return false;
      if (!q) return true;
      return (
        item.command.toLowerCase().includes(q) ||
        item.summary.toLowerCase().includes(q) ||
        item.syntax.toLowerCase().includes(q)
      );
    });
  }, [category, query]);

  return (
    <div className="space-y-8">
      <div className="space-y-4">
        <div className="flex flex-col gap-3 md:flex-row md:items-center md:justify-between">
          <div className="flex flex-wrap items-center gap-1 rounded-lg bg-slate-900 p-1 border border-slate-800">
            {CATEGORIES.map((cat) => (
              <button
                key={cat}
                type="button"
                onClick={() => setCategory(cat)}
                className={`px-3 py-1.5 text-xs font-medium rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                  category === cat ? 'bg-slate-800 text-white' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {cat}
              </button>
            ))}
          </div>

          <div className="relative md:w-72">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search commands..."
              aria-label="Search bot commands"
              className="w-full rounded-md border border-slate-800 bg-slate-900 py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-400 focus:outline-none"
            />
          </div>
        </div>

        <div className="overflow-x-auto rounded-lg border border-slate-800 bg-slate-900/60">
          <table className="w-full min-w-[760px] text-left text-sm">
            <thead>
              <tr className="border-b border-slate-800 text-xs font-medium text-slate-400">
                <th className="px-4 py-3">Command</th>
                <th className="px-4 py-3">Syntax</th>
                <th className="px-4 py-3">Category</th>
                <th className="px-4 py-3">Behavior</th>
                <th className="px-4 py-3 text-right">Quota</th>
                <th className="px-4 py-3 text-right">Cleanup</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-800/80">
              {filtered.length === 0 ? (
                <tr>
                  <td colSpan={6} className="px-4 py-10 text-center text-sm text-slate-400">
                    No commands match your search.
                  </td>
                </tr>
              ) : (
                filtered.map((cmd) => (
                  <tr key={cmd.command} className="hover:bg-slate-800/40 transition-colors">
                    <td className="px-4 py-3 font-mono text-xs font-medium text-sky-400 whitespace-nowrap">
                      {cmd.command}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-slate-300 whitespace-nowrap">
                      {cmd.syntax}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-400 whitespace-nowrap">
                      {cmd.category}
                    </td>
                    <td className="px-4 py-3 text-xs text-slate-300 max-w-md leading-relaxed">
                      {cmd.summary}
                    </td>
                    <td className="px-4 py-3 text-right text-xs text-slate-300 tabular-nums whitespace-nowrap">
                      {cmd.limit}
                    </td>
                    <td className="px-4 py-3 text-right text-xs text-slate-400 whitespace-nowrap">
                      {cmd.autoDelete}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>
      </div>

      <section className="space-y-3">
        <h2 className="text-base font-semibold text-slate-100">Upgrades over original Node.js implementation</h2>
        <div className="grid grid-cols-1 gap-4 md:grid-cols-2 lg:grid-cols-3">
          {UPGRADE_NOTES.map((note, idx) => (
            <div key={note.title} className="rounded-lg border border-slate-800 bg-slate-900/60 p-4 space-y-1.5">
              <div className="text-xs font-mono text-slate-500 tabular-nums">0{idx + 1}</div>
              <h3 className="text-sm font-semibold text-slate-100">{note.title}</h3>
              <p className="text-xs leading-relaxed text-slate-400">{note.detail}</p>
            </div>
          ))}
        </div>
      </section>
    </div>
  );
}
