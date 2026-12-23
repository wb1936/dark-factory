// Token usage for Pi seats, which the official `harness usage` cannot see (it reads only Claude Code and
// Codex logs). Reads each seat's Pi session files; no transcript content leaves this script.
//   node usage.mjs --out <result repo>/usage.json [--seats <file.json>] [--since <ISO time>] [--root <practice dir>]
// usage.json keeps the official schema ({workspace, sessions, models}) so `review` can price and flag it.
// Do not also pass the Claude bridge folders to `harness usage --home`: those turns are already counted here.
import { existsSync, readdirSync, readFileSync, writeFileSync } from 'node:fs';
import { join } from 'node:path';
import { pathToFileURL } from 'node:url';
import { parseArgs } from 'node:util';
import { practice, profile, roster } from './seat.mjs';

const FIELDS = ['input', 'cache_write', 'cache_read', 'output'];

function files(dir) {
  if (!existsSync(dir)) return [];
  return readdirSync(dir, { recursive: true }).filter(f => String(f).endsWith('.jsonl')).map(f => join(dir, String(f)));
}

function add(table, key, at, tokens) {
  const e = table[key] ??= { ...Object.fromEntries(FIELDS.map(f => [f, 0])), first: at, last: at };
  for (const f of FIELDS) e[f] += tokens[f] ?? 0;
  if (at < e.first) e.first = at;
  if (at > e.last) e.last = at;
  return e;
}

export function collect(root = practice, since = '') {
  const models = {}, seats = {}, seen = new Set();
  let sessions = 0, workspace;
  for (const name of roster.keys()) {
    const p = profile(name, root);
    workspace ??= p.work;
    const seat = seats[name] = { routes: {}, cost_usd: 0, replies: 0, sessions: 0, chain: p.chain, effort: p.effort };
    for (const file of files(p.sessions)) {
      const counted = new Set();
      for (const line of readFileSync(file, 'utf8').split('\n')) {
        if (!line.trim()) continue;
        const r = JSON.parse(line);
        const m = r.message;
        if (r.type !== 'message' || m?.role !== 'assistant' || !m.usage || !m.model) continue;
        const at = new Date(m.timestamp ?? r.timestamp).toISOString();
        // Forked sessions repeat their parent's entries; count each reply once.
        const id = m.responseId ?? `${m.provider}/${m.model}@${at}`;
        if (at < since || seen.has(id)) continue;
        seen.add(id);
        const tokens = { input: m.usage.input, cache_write: m.usage.cacheWrite, cache_read: m.usage.cacheRead, output: m.usage.output };
        const model = add(models, m.model, at, tokens);
        if (!counted.has(m.model)) { model.sessions = (model.sessions ?? 0) + 1; counted.add(m.model); }
        const route = add(seat.routes, `${m.provider}/${m.model}`, at, tokens);
        route.replies = (route.replies ?? 0) + 1;
        seat.cost_usd += m.usage.cost?.total ?? 0;
        seat.replies++;
      }
      if (counted.size) { sessions++; seat.sessions++; }
    }
    seat.cost_usd = +seat.cost_usd.toFixed(4);
    seat.fallback_used = Object.keys(seat.routes).some(r => r !== p.chain[0]);
  }
  return { usage: { workspace, sessions, models }, seats };
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
  const { values } = parseArgs({ options: { out: { type: 'string' }, seats: { type: 'string' }, since: { type: 'string', default: '' }, root: { type: 'string' } } });
  if (!values.out) throw new Error('usage: node usage.mjs --out <usage.json> [--seats <file>] [--since <ISO>] [--root <dir>]');
  const { usage, seats } = collect(values.root ?? practice, values.since ? new Date(values.since).toISOString() : '');
  writeFileSync(values.out, `${JSON.stringify(usage, null, 2)}\n`);
  if (values.seats) writeFileSync(values.seats, `${JSON.stringify(seats, null, 2)}\n`);
  for (const [name, s] of Object.entries(seats)) {
    const routes = Object.entries(s.routes).map(([r, e]) => `${r} ${e.replies} replies, ${e.output.toLocaleString()} out`).join('; ') || 'no replies';
    console.error(`${name}: ${routes}; Pi cost estimate $${s.cost_usd}${s.fallback_used ? ' (fallback used)' : ''}`);
  }
  console.error(`wrote ${values.out} from ${usage.sessions} session(s)`);
}
