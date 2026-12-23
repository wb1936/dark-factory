// Windows practice launcher. Only this process and its children see the seat environment.

import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, realpathSync, writeFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { dirname, join, parse, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { join_ } from './feed.mjs';

// Read before the seat environment is applied. The operator's Pi files are used in place, never copied:
// Pi locks auth.json, so a token refreshed by a seat stays valid for the operator's own Pi.
const realHome = homedir();
// BAND's room instructions use its own `band` CLI; seats need it on PATH with the real BAND config.
const jam = join(process.env.LOCALAPPDATA ?? join(realHome, 'AppData', 'Local'), 'jam');
const bandBin = join(dirname(jam), 'Programs', 'jam', 'bin');
const mainAgent = join(realHome, '.pi', 'agent');
export const mainAuth = join(mainAgent, 'auth.json');
export const mainModels = join(mainAgent, 'models.json');
// Routes and machine paths live in factory.json (FOUNDRY_CONFIG overrides), so this launcher is portable.
// Seat packages are provider extensions only: none may ship skills, prompts or context files. Do not route a
// seat through a provider that loads personal hooks (plain claude-bridge reads ~/.claude settings).
// On a quota, rate or availability error the seat retries the same prompt on the next chain entry
// (serveProfile); pi-fallback-models is not loaded, only its classifyError is reused (errorClassifier).
// Relative paths resolve against this folder.
const tilde = path => resolve(import.meta.dirname, path.replace(/^~(?=[\\/])/, realHome));
export const config = JSON.parse(readFileSync(process.env.FOUNDRY_CONFIG ?? join(import.meta.dirname, 'factory.json'), 'utf8'));
// commonPackages load in every seat (Oppi's tools and system prompt), after the seat's provider packages.
export const roster = new Map(Object.entries(config.seats).map(([seat, s]) => [seat, { ...s, packages: [...s.packages, ...(config.commonPackages ?? [])].map(tilde) }]));
export const packages = { antigravity: [...roster.values()].flatMap(s => s.packages).find(p => /pi-antigravity-acp-provider$/.test(p)) };
const git = config.gitDir;
const runtime = import.meta.dirname;
const pi = join(runtime, 'node_modules', '@earendil-works', 'pi-coding-agent');
const lab = dirname(runtime);
export const practice = join(lab, 'practice');

export function profile(seat, root = practice, auth = mainAuth, models = mainModels) {
  if (!roster.has(seat)) throw new Error(`Choose one of: ${[...roster.keys()].join(', ')}.`);
  const { effort, chain, packages: seatPackages } = roster.get(seat);
  const [provider, ...rest] = chain[0].split('/');
  const model = rest.join('/');
  const home = join(root, 'profiles', seat);
  const work = join(root, 'work');
  const agent = join(home, '.pi', 'agent');
  const sessions = join(agent, 'sessions');
  const temp = join(home, 'tmp');
  const local = join(home, 'AppData', 'Local');
  const roaming = join(home, 'AppData', 'Roaming');
  const system = process.env.SystemRoot;
  const env = {
    SystemRoot: system, WINDIR: system, ComSpec: join(system, 'System32', 'cmd.exe'),
    // Git's bash before System32: System32\bash.exe is the WSL launcher, and Oppi's bash tool spawns plain `bash`.
    PATHEXT: '.COM;.EXE;.BAT;.CMD', PATH: [dirname(process.execPath), join(git, 'cmd'), join(git, 'bin'), join(system, 'System32'), system,
      join(system, 'System32', 'WindowsPowerShell', 'v1.0'), join(root, 'venv', 'Scripts'), bandBin,
      join(runtime, 'bin'), ...(config.extraPath ?? []).map(tilde)].join(';'),
    JAM_CONFIG_DIR: jam,
    // Shared browser download for the checker, outside the private seat folders.
    PLAYWRIGHT_BROWSERS_PATH: join(root, 'ms-playwright'),
    // The Windows Python default (cp1252) cannot decode Docker's UTF-8 build logs.
    PYTHONUTF8: '1',
    OPPI_OUTPUT_DIR: join(temp, 'oppi-output'),
    // Team feed (feed-cli.mjs). Only the hub gets the decision-model key, read from a file, never logged.
    FEED_PROJECT: join(root, 'feed'), FEED_AGENT: roster.get(seat).handle ?? seat,
    FEED_HUB: roster.get(config.feed?.hub)?.handle ?? config.feed?.hub ?? '',
    ...(seat === config.feed?.hub && existsSync(tilde(config.feed.keyFile)) ? { OPENROUTER_API_KEY: readFileSync(tilde(config.feed.keyFile), 'utf8').trim() } : {}),
    // HOME stays private, so Pi finds no ~/.agents skills. USERPROFILE (os.homedir) stays real, so provider
    // extensions reach their sign-ins in place: Claude account folders and the Antigravity engine.
    HOME: home, USERPROFILE: realHome, HOMEDRIVE: parse(realHome).root.slice(0, 2), HOMEPATH: realHome.slice(2),
    LOCALAPPDATA: local, APPDATA: roaming, TMP: temp, TEMP: temp, TMPDIR: temp,
    PI_CODING_AGENT_DIR: agent, PI_CODING_AGENT_SESSION_DIR: sessions, PI_OFFLINE: '1',
    GIT_CONFIG_NOSYSTEM: '1', GIT_CONFIG_GLOBAL: 'NUL', GIT_TERMINAL_PROMPT: '0',
    GIT_AUTHOR_NAME: seat, GIT_AUTHOR_EMAIL: `${seat}@foundry.invalid`,
    GIT_COMMITTER_NAME: seat, GIT_COMMITTER_EMAIL: `${seat}@foundry.invalid`,
  };
  return { seat, role: roster.get(seat).role ?? seat, provider, model, effort, chain, packages: seatPackages, work, root, home, agent, sessions, env, auth, models,
    dirs: [work, sessions, temp, local, roaming] };
}

// Context files load even when Pi project trust is off. Keep the working root clean.
export function checkWorkspace(work, requested) {
  if (!requested || resolve(requested).toLowerCase() !== work.toLowerCase()) throw new Error('Unexpected ACP working directory');
  for (let dir = work; ; dir = dirname(dir)) {
    if (realpathSync.native(dir).toLowerCase() !== dir.toLowerCase()) throw new Error('Use an unlinked practice directory');
    for (const name of ['.pi', '.agents', 'AGENTS.md', 'AGENTS.override.md', 'CLAUDE.md']) {
      if (existsSync(join(dir, name))) throw new Error(`Unexpected project resource: ${join(dir, name)}`);
    }
    if (dir === dirname(dir)) break;
  }
}

export async function prepare(p) {
  for (const dir of p.dirs) {
    mkdirSync(dir, { recursive: true });
    if (realpathSync.native(dir).toLowerCase() !== dir.toLowerCase()) throw new Error('Refusing redirected profile directory');
  }
  checkWorkspace(p.work, p.work);
  for (const item of ['AGENTS.override.md', 'CLAUDE.md', 'SYSTEM.md', 'APPEND_SYSTEM.md',
    'mcp.json', 'models.json', 'skills', 'prompts', 'trust.json']) {
    if (existsSync(join(p.agent, item))) throw new Error(`Unexpected profile resource: ${item}`);
  }
  // BAND does not inject owner instructions into ACP runtimes, so the seat loads its published mandate itself,
  // verbatim, as Pi's global context file. Nothing else becomes a standing instruction.
  const mandate = join(p.agent, 'AGENTS.md');
  if (config.mandates) writeFileSync(mandate, readFileSync(join(tilde(config.mandates), `${p.seat}.md`)));
  else if (existsSync(mandate)) throw new Error('Unexpected profile resource: AGENTS.md');
  if (existsSync(join(p.home, '.agents'))) throw new Error('Unexpected home skills');
  // Pi auto-loads code from agent/extensions; keep it empty.
  const ext = join(p.agent, 'extensions');
  mkdirSync(ext, { recursive: true });
  if (readdirSync(ext).length) throw new Error('Unexpected profile resource: extensions');
  const settings = join(p.agent, 'settings.json');
  const fixed = {
    defaultProvider: p.provider, defaultModel: p.model, defaultThinkingLevel: p.effort,
    defaultProjectTrust: 'never', enableSkillCommands: false, enableAnalytics: false,
    shellPath: join(git, 'bin', 'bash.exe'), packages: p.packages,
  };
  writeFileSync(settings, `${JSON.stringify(fixed, null, 2)}\n`);
  // Non-secret provider configuration, written fresh (never copied from the operator profile).
  // pi-provider-clone silently ignores a store without an ISO createdAt.
  const files = { 'provider-clones.json': { version: 1, clones: (config.providerClones ?? []).map(c => ({ ...c, createdAt: '2026-12-17T00:00:00.000Z' })) } };
  for (const id of config.claudeBridgeConfigs ?? []) files[`${id}.json`] = { provider: { pathToClaudeCodeExecutable: tilde(config.claudeCodeExecutable) } };
  if (p.packages.includes(packages.antigravity) && config.antigravity) files[join('antigravity-acp-provider', 'config.json')] = config.antigravity;
  for (const [file, value] of Object.entries(files)) {
    mkdirSync(dirname(join(p.agent, file)), { recursive: true });
    writeFileSync(join(p.agent, file), `${JSON.stringify(value, null, 2)}\n`);
  }
  // Register the seat on the team feed with its role (no model call).
  if (config.feed) await join_(p.env.FEED_PROJECT, p.env.FEED_AGENT, p.role);
}

// Antigravity keeps its Google token beside its memory (brain/). Seats get the token only, so they start
// with empty memory and no GEMINI.md. Google refresh tokens do not rotate, so the operator copy stays valid.
// settings.json only names the auth type ({"auth":{"type":"oauth-personal"}}); without it agy asks to sign in.
export function antigravityToken(p, source = join(mainAgent, 'antigravity-acp-provider', 'gemini', 'antigravity-acp')) {
  if (!p.packages.includes(packages.antigravity)) return;
  const dir = join(p.agent, 'antigravity-acp-provider', 'gemini', 'antigravity-acp');
  mkdirSync(dir, { recursive: true });
  for (const file of ['acp_token.json', 'settings.json']) {
    if (!existsSync(join(dir, file))) copyFileSync(join(source, file), join(dir, file));
  }
}

async function run() {
  // Optional root: a fresh directory (empty profiles and workspace) for the submitted run.
  const [, , seat, action = 'acp', root = practice] = process.argv;
  if (!['init', 'acp'].includes(action)) throw new Error('Expected init or acp');
  const p = profile(seat, resolve(root));
  await prepare(p);
  antigravityToken(p);
  if (action === 'init') return console.log(`${seat}: ${p.chain.join(' > ')}:${p.effort} | ${p.home}`);
  return serveProfile(p);
}

// Seats may use and refresh the operator's Pi sign-ins but never add, replace or remove them.
export async function sharedAuth(p) {
  const { loadPiHost, piSdk } = await import('@openma/pi-acp');
  await loadPiHost({ explicit: pi });
  const runtime = await piSdk.ModelRuntime.create({ authPath: p.auth, modelsPath: p.models });
  for (const name of ['login', 'logout', 'setRuntimeApiKey', 'removeRuntimeApiKey']) {
    runtime[name] = async () => { throw new Error('Sign in or out with your normal Pi, not through a BAND seat.'); };
  }
  return runtime;
}

// No import of the adapter or Pi until the profile and environment are isolated.
function isolate(p) {
  for (const key of Object.keys(process.env)) delete process.env[key];
  Object.assign(process.env, p.env);
  process.chdir(p.work);
}

// Token totals for one turn, from the replies Pi recorded in the session file since the turn started.
export function turnUsage(file, startMs) {
  if (!file || !existsSync(file)) return undefined;
  const u = { inputTokens: 0, outputTokens: 0, cachedReadTokens: 0, cachedWriteTokens: 0, thoughtTokens: 0, totalTokens: 0 };
  let cost = 0, replies = 0;
  const routes = new Set();
  for (const line of readFileSync(file, 'utf8').split('\n')) {
    if (!line.trim()) continue;
    const m = JSON.parse(line).message;
    if (m?.role !== 'assistant' || !m.usage || Date.parse(m.timestamp) < startMs) continue;
    u.inputTokens += m.usage.input ?? 0;
    u.outputTokens += m.usage.output ?? 0;
    u.cachedReadTokens += m.usage.cacheRead ?? 0;
    u.cachedWriteTokens += m.usage.cacheWrite ?? 0;
    u.thoughtTokens += m.usage.reasoning ?? 0;
    cost += m.usage.cost?.total ?? 0;
    routes.add(`${m.provider}/${m.model}`);
    replies++;
  }
  if (!replies) return undefined;
  u.totalTokens = u.inputTokens + u.outputTokens + u.cachedReadTokens + u.cachedWriteTokens;
  return { ...u, _meta: { pi: { costUsd: +cost.toFixed(6), replies, routes: [...routes] } } };
}

let classify;
// Same error buckets as pi-fallback-models; anything unclassifiable (context overflow, cancel) is not retried.
export async function retryable(error) {
  classify ??= (await import(pathToFileURL(tilde(config.errorClassifier)).href)).classifyError;
  return classify(JSON.stringify(error)) !== 'ignore';
}

export async function serveProfile(p) {
  isolate(p);
  const modelRuntime = await sharedAuth(p);
  const { resolveSettings, serve, stdioStream } = await import('@openma/pi-acp');
  const settings = resolveSettings(['--agent-dir', p.agent, '--session-dir', p.sessions,
    '--model', `${p.provider}/${p.model}:${p.effort}`, '--no-delegation']);
  const stream = stdioStream();
  const calls = new Map(), sessionFiles = new Map(), routes = new Map();
  const route = session => p.chain[routes.get(session) ?? 0];
  let inject, synthetic = 0;
  const guard = new TransformStream({ start(c) { inject = c; }, transform(message, controller) {
    if (message.id !== undefined && message.method) calls.set(message.id, { method: message.method, params: message.params, sessionId: message.params?.sessionId, start: Date.now() });
    if (message.method?.startsWith('session/') && (message.params?.cwd || ['session/new', 'session/load'].includes(message.method))) {
      checkWorkspace(p.work, message.params?.cwd);
      if (message.params?.additionalDirectories?.length) throw new Error('No additional directories allowed');
    }
    // The seat owns its model and thinking level; a client (BAND) setting cannot change them.
    if (message.method === 'session/set_model') message.params.modelId = route(message.params.sessionId);
    if (message.method === 'session/set_config_option' && message.params?.configId === 'model') message.params.value = route(message.params.sessionId);
    if (message.method === 'session/set_config_option' && message.params?.configId === 'thinking') message.params.value = p.effort;
    controller.enqueue(message);
  }});
  // Fill standard ACP fields the adapter leaves empty, so BAND can show the model and per-turn tokens.
  const report = new TransformStream({ async transform(message, controller) {
    const call = message.id !== undefined && !message.method ? calls.get(message.id) : undefined;
    if (call) calls.delete(message.id);
    if (call?.method === 'fallback') {
      // Our own model switch: on success resend the prompt under its original id, else report the original error.
      if (message.error) controller.enqueue(call.failed);
      else {
        calls.set(call.prompt.id, call.prompt.call);
        inject.enqueue({ jsonrpc: '2.0', id: call.prompt.id, method: 'session/prompt', params: call.prompt.call.params });
      }
      return;
    }
    if (call?.method === 'session/prompt' && message.error && (routes.get(call.sessionId) ?? 0) + 1 < p.chain.length &&
        await retryable(message.error)) {
      routes.set(call.sessionId, (routes.get(call.sessionId) ?? 0) + 1);
      const id = `seat-fallback-${++synthetic}`;
      calls.set(id, { method: 'fallback', failed: message, prompt: { id: message.id, call } });
      inject.enqueue({ jsonrpc: '2.0', id, method: 'session/set_config_option',
        params: { sessionId: call.sessionId, configId: 'model', value: route(call.sessionId) } });
      return;
    }
    const result = message.result;
    if (call && result && ['session/new', 'session/load', 'session/resume', 'session/fork'].includes(call.method)) {
      const id = result.sessionId ?? call.sessionId;
      if (id && result._meta?.pi?.sessionFile) sessionFiles.set(id, result._meta.pi.sessionFile);
      result.models ??= { currentModelId: route(id), availableModels: p.chain.map(modelId => ({ modelId, name: modelId })) };
    }
    if (call?.method === 'session/prompt' && result && !result.usage) {
      const usage = turnUsage(sessionFiles.get(call.sessionId), call.start);
      if (usage) result.usage = usage;
    }
    controller.enqueue(message);
  }});
  report.readable.pipeTo(stream.writable);
  const server = serve({ settings, modelRuntime, stream: { writable: report.writable, readable: stream.readable.pipeThrough(guard) } });
  await server.closed;
}

if (resolve(process.argv[1]) === fileURLToPath(import.meta.url)) await run();
