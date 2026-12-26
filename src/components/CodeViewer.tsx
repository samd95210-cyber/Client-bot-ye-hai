import { Check, Copy, Download, Search } from 'lucide-react';
import { useMemo, useState } from 'react';

export interface StudioFile {
  id: string;
  filename: string;
  label: string;
  language: string;
  content: string;
}

interface CodeViewerProps {
  files: StudioFile[];
  onDownload: (file: StudioFile) => void;
}

export function CodeViewer({ files, onDownload }: CodeViewerProps) {
  const [activeId, setActiveId] = useState(files[0].id);
  const [query, setQuery] = useState('');
  const [copiedId, setCopiedId] = useState<string | null>(null);

  const activeFile = files.find((f) => f.id === activeId) ?? files[0];
  const lines = useMemo(() => activeFile.content.split('\n'), [activeFile.content]);

  const matchCount = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return 0;
    return lines.filter((line) => line.toLowerCase().includes(q)).length;
  }, [lines, query]);

  const visibleLines = useMemo(() => {
    const q = query.trim().toLowerCase();
    return lines
      .map((text, index) => ({ number: index + 1, text, matched: q.length > 0 && text.toLowerCase().includes(q) }))
      .filter((row) => !q || row.matched);
  }, [lines, query]);

  async function handleCopy() {
    try {
      await navigator.clipboard.writeText(activeFile.content);
      setCopiedId(activeFile.id);
      window.setTimeout(() => setCopiedId((prev) => (prev === activeFile.id ? null : prev)), 1800);
    } catch {
      setCopiedId(null);
    }
  }

  const sizeKb = (new TextEncoder().encode(activeFile.content).length / 1024).toFixed(1);

  return (
    <div className="space-y-4">
      <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
        <div className="flex flex-wrap items-center gap-1 rounded-lg bg-slate-900 p-1 border border-slate-800">
          {files.map((file) => {
            const active = file.id === activeFile.id;
            return (
              <button
                key={file.id}
                type="button"
                onClick={() => {
                  setActiveId(file.id);
                  setQuery('');
                }}
                className={`px-3 py-1.5 text-xs font-medium rounded-md transition-colors whitespace-nowrap shrink-0 cursor-pointer ${
                  active ? 'bg-slate-800 text-white' : 'text-slate-400 hover:text-slate-200'
                }`}
              >
                {file.filename}
              </button>
            );
          })}
        </div>

        <div className="flex items-center gap-2">
          <div className="relative flex-1 lg:w-64">
            <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
            <input
              type="text"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter lines..."
              aria-label="Filter source code lines"
              className="w-full rounded-md border border-slate-800 bg-slate-900 py-1.5 pl-8 pr-3 text-xs text-slate-100 placeholder:text-slate-500 focus:border-sky-400 focus:outline-none"
            />
          </div>
          <button
            type="button"
            onClick={handleCopy}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 transition-colors whitespace-nowrap shrink-0 cursor-pointer"
          >
            {copiedId === activeFile.id ? <Check className="h-3.5 w-3.5 text-emerald-400" /> : <Copy className="h-3.5 w-3.5" />}
            <span>{copiedId === activeFile.id ? 'Copied' : 'Copy'}</span>
          </button>
          <button
            type="button"
            onClick={() => onDownload(activeFile)}
            className="inline-flex items-center gap-1.5 rounded-md border border-slate-700 bg-slate-900 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800 transition-colors whitespace-nowrap shrink-0 cursor-pointer"
          >
            <Download className="h-3.5 w-3.5" />
            <span>Download</span>
          </button>
        </div>
      </div>

      <div className="overflow-hidden rounded-lg border border-slate-800 bg-[#0d1424]">
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-900/70 px-4 py-2.5 text-xs text-slate-400">
          <div className="flex items-center gap-2 font-mono">
            <span className="text-slate-200 font-medium">{activeFile.filename}</span>
            <span aria-hidden="true">·</span>
            <span>{activeFile.language}</span>
          </div>
          <div className="flex items-center gap-2 tabular-nums">
            {query.trim() ? (
              <span>{matchCount} matching {matchCount === 1 ? 'line' : 'lines'}</span>
            ) : (
              <span>{lines.length.toLocaleString()} lines</span>
            )}
            <span aria-hidden="true">·</span>
            <span>{sizeKb} KB</span>
          </div>
        </div>

        <div className="max-h-[620px] overflow-auto">
          {visibleLines.length === 0 ? (
            <div className="px-4 py-12 text-center text-sm text-slate-400">
              No lines matched &ldquo;{query}&rdquo;.
              <button
                type="button"
                onClick={() => setQuery('')}
                className="ml-2 text-sky-400 hover:underline cursor-pointer"
              >
                Clear filter
              </button>
            </div>
          ) : (
            <pre className="py-3 text-[12.5px] leading-6 font-mono text-slate-200">
              <code>
                {visibleLines.map((row) => (
                  <div
                    key={row.number}
                    className={`flex px-4 hover:bg-slate-800/40 ${row.matched ? 'bg-sky-500/10' : ''}`}
                  >
                    <span className="mr-5 w-10 shrink-0 select-none text-right text-slate-600 tabular-nums">
                      {row.number}
                    </span>
                    <span className="whitespace-pre">{row.text || ' '}</span>
                  </div>
                ))}
              </code>
            </pre>
          )}
        </div>
      </div>
    </div>
  );
}
