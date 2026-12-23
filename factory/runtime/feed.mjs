#!/usr/bin/env node
// Local board by default. Optional --openrouter ranks posts for each agent (see SKILL.md).
// Design taken from GoyalIshaan/one_piece packages/engine/src/push-feed.ts (Arm C, jev-feed).
// One feed per project, stored in <project>/.subagent-feed. --project defaults to the cwd; children whose cwd
// differs (worktrees) must pass the absolute project path.
//   node feed.mjs join  <agent> --task "<brief>" [--files "a.ts,b.ts"] [--project <dir>]
//   node feed.mjs post  <agent> --text "<post>" [--reply <postId>] [--project <dir>]
//   node feed.mjs pull  <agent> [--project <dir>]
//   node feed.mjs stats [--project <dir>]
import { appendFileSync, existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { pathToFileURL } from "node:url";
import { parseArgs } from "node:util";

export const MODEL = { provider: "openrouter-decisions", id: "liquid/d1.3-ultra" };
export const QUEUE_THRESHOLD = 0.65;
export const URGENT_THRESHOLD = 1.55;
const CHUNK = 20; // agents per classifier call, and posts seeded for a new agent
const TIMEOUT_MS = 20_000;
const RUBRIC = [
	"0: Irrelevant to this agent's files, interfaces, or sub-goal (do not add to feed).",
	"1: Relevant context or related subsystem update (queue quietly in personal feed until batch read).",
	"2: Urgent blocker, breaking interface/contract change, counterexample, or direct duplicate-work warning for this agent (notify immediately).",
];
const ID = /^[\w.-]{0,63}[\w-]$/;

export const feedDir = (project) => join(resolve(project ?? process.cwd()), ".subagent-feed");
function checkId(value, what) {
	if (!ID.test(String(value ?? ""))) throw new Error(`${what} must match ${ID}: ${value}`);
	return value;
}
const readJsonl = (file) => (existsSync(file) ? readFileSync(file, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l)) : []);
const append = (file, record) => appendFileSync(file, JSON.stringify(record) + "\n");
const clip = (text, n) => (text.length > n ? text.slice(0, n) + "…" : text);
const agents = (dir) => readdirSync(join(dir, "agents")).filter((f) => f.endsWith(".json")).map((f) => JSON.parse(readFileSync(join(dir, "agents", f), "utf8")));
const profileLine = (a) => `- ${a.agent} (task="${clip(a.task, 400)}"${a.files.length ? ` | files=[${a.files.slice(0, 10).join(", ")}]` : ""})`;
const postBlock = (p) => `[${p.id}] by @${p.agent}${p.reply_to ? ` (reply to ${p.reply_to})` : ""}:\n${clip(p.text, 4000)}`;

function ensure(dir) {
	for (const sub of ["agents", "inbox"]) mkdirSync(join(dir, sub), { recursive: true });
	// Keep feed data out of the project's git history.
	if (!existsSync(join(dir, ".gitignore"))) writeFileSync(join(dir, ".gitignore"), "*\n");
	return dir;
}

export async function openRouter({ state, questions }) {
	const key = process.env.OPENROUTER_API_KEY;
	if (!key) throw new Error("OPENROUTER_API_KEY is not set");
	const response = await fetch("https://openrouter.ai/api/v1/decisions", {
		method: "POST", redirect: "error", signal: AbortSignal.timeout(TIMEOUT_MS),
		headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
		body: JSON.stringify({ model: MODEL.id, state, questions }),
	});
	if (!response.ok) throw new Error(`OpenRouter HTTP ${response.status}`);
	const { answers } = await response.json();
	return { stopReason: "stop", answers };
}

// Ask one score question per item; a missing answer or failed call yields null, never a guess.
async function scoreMany(state, labels, classify) {
	if (!classify || !labels.length) return { scores: labels.map(() => null) };
	const questions = Object.fromEntries(labels.map((instructions, i) => [`q${i}`, { type: "score", instructions, criteria: RUBRIC }]));
	let result;
	try {
		result = await classify({ state, questions });
	} catch {
		return { scores: labels.map(() => null), error: "classifier unavailable" };
	}
	const scores = labels.map((_, i) => {
		const answer = result?.answers?.[`q${i}`];
		const s = answer?.score;
		return result?.stopReason === "stop" && answer?.type === "score" && Number.isFinite(s) && s >= 0 && s <= 2 ? s : null;
	});
	return { scores, error: scores.includes(null) ? "missing or invalid score" : undefined };
}

function deliver(dir, agent, post, score, reason) {
	const urgent = reason === "mention" || reason === "reply" || (score !== null && score >= URGENT_THRESHOLD);
	append(join(dir, "inbox", `${agent}.jsonl`), { post: post.id, score, urgent, reason, at: new Date().toISOString() });
}

export async function join_(project, agent, task, files = [], classify) {
	const dir = ensure(feedDir(project));
	checkId(agent, "agent");
	const file = join(dir, "agents", `${agent}.json`);
	const first = !existsSync(file);
	writeFileSync(file, JSON.stringify({ agent, task: String(task ?? ""), files, joinedAt: new Date().toISOString() }));
	if (!first) return { agent, seeded: 0 };
	// Catch-up: score the latest posts for the new agent in one call.
	const history = readJsonl(join(dir, "board.jsonl")).filter((p) => p.agent !== agent).slice(-CHUNK);
	if (!history.length) return { agent, seeded: 0 };
	const recent = history.filter((p) => !p.mentions.includes(agent));
	for (const p of history) {
		if (p.mentions.includes(agent)) deliver(dir, agent, p, 2, "mention");
	}
	const profile = { agent, task: String(task ?? ""), files };
	const state = ["NEWLY SPAWNED AGENT:", profileLine(profile), "", "EARLIER SWARM BOARD POSTS:", ...recent.map(postBlock)].join("\n");
	const { scores, error } = await scoreMany(state, recent.map((p) => `How relevant and urgent is post [${p.id}] to this newly spawned agent's task and files?`), classify);
	let seeded = history.length - recent.length;
	recent.forEach((p, i) => {
		const s = scores[i];
		if (s === null || s >= QUEUE_THRESHOLD) { deliver(dir, agent, p, s, s === null ? "unscored" : "seed"); seeded++; }
	});
	append(join(dir, "log.jsonl"), { kind: "seed", agent, candidates: history.length, delivered: seeded, error, at: new Date().toISOString() });
	return { agent, seeded, error };
}

export function post(project, agent, text, replyTo) {
	const dir = ensure(feedDir(project));
	checkId(agent, "agent");
	if (!existsSync(join(dir, "agents", `${agent}.json`))) throw new Error(`agent ${agent} has not joined this project's feed; run join first`);
	if (!String(text ?? "").trim()) throw new Error("--text is empty");
	const record = {
		id: `p${Date.now().toString(36)}${Math.random().toString(36).slice(2, 6)}`,
		at: new Date().toISOString(), agent, text: String(text), reply_to: replyTo ?? null,
		mentions: [...String(text).matchAll(/@([\w.-]{0,63}[\w-])(?=\.*(?:[^\w.-]|$))/g)].map((m) => m[1]),
	};
	append(join(dir, "board.jsonl"), record);
	return record;
}

export async function scorePost(project, id, classify) {
	const dir = feedDir(project);
	const board = readJsonl(join(dir, "board.jsonl"));
	const p = board.find((x) => x.id === id);
	if (!p) throw new Error(`post ${id} not found`);
	const parent = p.reply_to ? board.find((x) => x.id === p.reply_to) : undefined;
	const started = Date.now();
	const scored = [], routed = [];
	const send = (agent, score, reason) => { deliver(dir, agent, p, score, reason); routed.push({ agent, score, reason }); };
	for (const a of agents(dir).filter((a) => a.agent !== p.agent)) {
		// Mentions and direct replies to the agent's own post skip the classifier and are urgent.
		if (p.mentions.includes(a.agent)) send(a.agent, 2, "mention");
		else if (parent?.agent === a.agent) send(a.agent, 2, "reply");
		else scored.push(a);
	}
	const chunks = [];
	for (let i = 0; i < scored.length; i += CHUNK) chunks.push(scored.slice(i, i + CHUNK));
	let delivered = 0, errors = [];
	await Promise.all(chunks.map(async (chunk) => {
		const state = ["NEW SWARM BOARD POST:", postBlock(p), "", "ACTIVE CANDIDATE AGENTS:", ...chunk.map(profileLine)].join("\n");
		const { scores, error } = await scoreMany(state, chunk.map((a) => `How relevant and urgent is the NEW SWARM BOARD POST to agent ${a.agent}'s active task, owned/recent files, or dependencies?`), classify);
		if (error) errors.push(error);
		chunk.forEach((a, i) => {
			const s = scores[i];
			// Unscored posts are delivered rather than lost; stats reports them.
			if (s === null || s >= QUEUE_THRESHOLD) { send(a.agent, s, s === null ? "unscored" : "relevant"); delivered++; }
		});
	}));
	append(join(dir, "log.jsonl"), { kind: "post", post: id, candidates: scored.length, delivered, errors: errors.length ? errors : undefined, ms: Date.now() - started, at: new Date().toISOString() });
	return { candidates: scored.length, delivered, errors, routed };
}

export function pull(project, agent) {
	const dir = feedDir(project);
	checkId(agent, "agent");
	const inbox = readJsonl(join(dir, "inbox", `${agent}.jsonl`));
	const cursorFile = join(dir, "inbox", `${agent}.cursor`);
	const cursor = existsSync(cursorFile) ? Number(readFileSync(cursorFile, "utf8")) : 0;
	const byPost = new Map();
	for (const item of inbox.slice(cursor)) {
		const prev = byPost.get(item.post);
		if (!prev || item.urgent > prev.urgent || (item.score ?? 0) > (prev.score ?? 0)) byPost.set(item.post, item);
	}
	writeFileSync(cursorFile, String(inbox.length));
	const board = new Map(readJsonl(join(dir, "board.jsonl")).map((p) => [p.id, p]));
	return [...byPost.values()]
		.sort((a, b) => b.urgent - a.urgent || (b.score ?? 0) - (a.score ?? 0))
		.map((item) => ({ ...item, ...board.get(item.post), id: item.post }));
}

export function stats(project) {
	const dir = ensure(feedDir(project));
	const log = readJsonl(join(dir, "log.jsonl"));
	const posts = log.filter((l) => l.kind === "post");
	const candidates = posts.reduce((n, l) => n + l.candidates, 0);
	const delivered = posts.reduce((n, l) => n + l.delivered, 0);
	const perAgent = agents(dir).map(({ agent }) => {
		const inbox = readJsonl(join(dir, "inbox", `${agent}.jsonl`));
		const cursorFile = join(dir, "inbox", `${agent}.cursor`);
		const unread = inbox.slice(existsSync(cursorFile) ? Number(readFileSync(cursorFile, "utf8")) : 0);
		return { agent, received: inbox.length, unread: unread.length, unreadUrgent: unread.filter((i) => i.urgent).length };
	});
	return {
		posts: readJsonl(join(dir, "board.jsonl")).length,
		scoredPosts: posts.length,
		dropRate: candidates ? +(1 - delivered / candidates).toFixed(3) : null,
		classifierErrors: log.filter((l) => l.errors || l.error).length,
		agents: perAgent,
	};
}

async function main(argv) {
	const { positionals: [cmd, agentOrId], values } = parseArgs({
		args: argv, allowPositionals: true,
		options: { openrouter: { type: "boolean" }, project: { type: "string" }, task: { type: "string" }, files: { type: "string" }, text: { type: "string" }, reply: { type: "string" } },
	});
	if (!cmd) throw new Error("usage: feed.mjs join|post|pull|stats <agent> [--project|--task|--files|--text|--reply|--openrouter]");
	const project = resolve(values.project ?? process.cwd());
	const classify = values.openrouter ? openRouter : undefined;
	if (classify && !process.env.OPENROUTER_API_KEY) throw new Error("--openrouter requires OPENROUTER_API_KEY");
	if (cmd === "join") {
		const files = (values.files ?? "").split(",").map((f) => f.trim()).filter(Boolean);
		console.log(JSON.stringify(await join_(project, agentOrId, values.task, files, classify)));
	} else if (cmd === "post") {
		const record = post(project, agentOrId, values.text, values.reply);
		const result = await scorePost(project, record.id, classify);
		console.log(`posted ${record.id}`);
		if (result.errors.length) console.error("Scoring incomplete; missing scores delivered unscored.");
	} else if (cmd === "pull") {
		const items = pull(project, agentOrId);
		if (!items.length) console.log("feed empty");
		for (const i of items) console.log(`[${i.urgent ? "URGENT" : i.score === null ? "unscored" : `score ${i.score.toFixed(2)}`}${i.reason === "mention" || i.reason === "reply" ? ` ${i.reason}` : ""}] ${i.id} @${i.agent}${i.reply_to ? ` re ${i.reply_to}` : ""}: ${i.text}`);
	} else if (cmd === "stats") {
		console.log(JSON.stringify(stats(project), null, 2));
	} else throw new Error(`unknown command ${cmd}`);
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
	main(process.argv.slice(2)).catch((error) => { console.error(String(error?.message ?? error)); process.exit(1); });
}
