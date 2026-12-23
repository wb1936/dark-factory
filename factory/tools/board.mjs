#!/usr/bin/env node
// Task board with locked claims. One SQLite file per project in <project>/.task-board.
// Every change runs inside BEGIN IMMEDIATE, so two processes can never take the same task.
// Status: open -> claimed -> review -> done; a rejected review or a release goes back to open.
// claim records the lines in the task's files; done and release refuse if any of them have disappeared.
import { existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { isAbsolute, join, relative, resolve } from "node:path";
import { fileURLToPath, pathToFileURL } from "node:url";
import { parseArgs } from "node:util";
import { DatabaseSync } from "node:sqlite";

const USAGE = `board.mjs <command> <agent> [options]   (all take --project <dir>, default cwd)
  add     <agent> --title "<t>" [--detail "<done check>"] [--files "a,b"] [--after "1,2"]
  claim   <agent> [--id N] [--minutes 30] [--wait 90]
  renew   <agent> --id N [--minutes 30]
  done    <agent> --id N --result "<evidence>" [--removed-ok "<why>"]
  release <agent> --id N --result "<why>" [--removed-ok "<why>"]
  verify  <agent> --id N (--pass | --reject) --result "<what was checked>"
  list    [--status open|claimed|review|done] [--history]
  brief   <agent>`;
const AGENT = /^[\w.-]{1,64}$/;
const DEFAULT_MINUTES = 30;
const DEFAULT_WAIT = 90; // seconds claim waits for a blocked task; under common shell timeouts
const POLL_MS = 2000;
const PARK_AFTER = 2; // different agents releasing a task, after which it is offered only by --id
const IDLE_MS = 10 * 60_000; // an expired lock stays held while its files are this fresh

const rootOf = (project) => resolve(project ?? process.cwd());

function open(project) {
	// A mistyped path must not quietly start a second, empty board.
	if (!existsSync(rootOf(project))) throw new Error(`--project does not exist: ${rootOf(project)}`);
	const dir = join(rootOf(project), ".task-board");
	mkdirSync(dir, { recursive: true });
	// Keep board data out of the project's git history.
	if (!existsSync(join(dir, ".gitignore"))) writeFileSync(join(dir, ".gitignore"), "*\n");
	const db = new DatabaseSync(join(dir, "board.db"));
	db.exec("PRAGMA busy_timeout = 15000");
	db.exec(`CREATE TABLE IF NOT EXISTS tasks (
		id INTEGER PRIMARY KEY, title TEXT NOT NULL, detail TEXT NOT NULL, files TEXT NOT NULL, deps TEXT NOT NULL,
		status TEXT NOT NULL DEFAULT 'open', owner TEXT, lease_until INTEGER, result TEXT, snapshot TEXT NOT NULL DEFAULT '{}',
		added_by TEXT NOT NULL, checked_by TEXT, history TEXT NOT NULL DEFAULT '')`);
	return db;
}

function write(project, fn) {
	const db = open(project);
	try {
		db.exec("BEGIN IMMEDIATE");
		const out = fn(db);
		db.exec("COMMIT");
		return out;
	} finally {
		db.close(); // closing rolls back an unfinished transaction
	}
}

const filesOf = (row) => JSON.parse(row.files);
const show = ({ snapshot, ...row }) => ({ ...row, files: filesOf(row), deps: JSON.parse(row.deps), lease_until: row.lease_until && new Date(row.lease_until).toISOString() });
const all = (db) => db.prepare("SELECT * FROM tasks ORDER BY id").all();
const get = (db, id) => {
	const row = db.prepare("SELECT * FROM tasks WHERE id = ?").get(Number(id));
	if (!row) throw new Error(`no task ${id}`);
	return row;
};
function set(db, id, fields, note) {
	const keys = Object.keys(fields);
	db.prepare(`UPDATE tasks SET ${keys.map((k) => `${k} = ?`).join(", ")}, history = history || ? WHERE id = ?`)
		.run(...keys.map((k) => fields[k]), `${new Date().toISOString()} ${note.replaceAll("\n", " ")}\n`, id);
	return show(get(db, id));
}
function checkAgent(agent) {
	if (!AGENT.test(String(agent ?? ""))) throw new Error(`agent id must match ${AGENT}: ${agent}`);
}
function need(value, flag) {
	if (!String(value ?? "").trim()) throw new Error(`${flag} is required`);
	return String(value);
}
function lease(minutes, now) {
	const m = Number(minutes ?? DEFAULT_MINUTES);
	if (!(m > 0 && m <= 1440)) throw new Error(`--minutes must be above 0 and at most 1440: ${minutes}`);
	return now + m * 60_000;
}
function mine(db, agent, id) {
	const row = get(db, id);
	if (row.status !== "claimed" || row.owner !== agent) {
		throw new Error(`task ${row.id} is not yours: status=${row.status} owner=${row.owner ?? "none"}. Stop work on it.`);
	}
	return row;
}

// One spelling per file, so two tasks naming the same file always collide.
function projectFile(root, file) {
	const abs = resolve(root, file.trim().replaceAll("\\", "/"));
	const rel = relative(root, abs).replaceAll("\\", "/");
	if (!rel || rel === ".." || rel.startsWith("../") || isAbsolute(rel)) throw new Error(`--files must name files inside the project: ${file}`);
	if (/[*?]/.test(rel) || (existsSync(abs) && statSync(abs).isDirectory())) throw new Error(`--files takes single files, not folders or patterns: ${file}`);
	return rel;
}
const fileKey = (f) => (process.platform === "linux" ? f : f.toLowerCase());

// Lines with a letter or digit; lone braces and blank lines carry no work worth protecting.
function linesOf(root, file) {
	try {
		const text = readFileSync(resolve(root, file), "utf8");
		if (text.includes("\0")) return []; // binary: there are no lines to protect
		return text.split("\n").map((l) => l.trim()).filter((l) => /[\p{L}\p{N}]/u.test(l));
	} catch (error) {
		if (error.code === "ENOENT" || error.code === "EISDIR") return [];
		throw error;
	}
}
const touched = (root, file, now) => existsSync(resolve(root, file)) && now - statSync(resolve(root, file)).mtimeMs < IDLE_MS;

// Catches a whole-file rewrite from a stale read, which the lock alone cannot.
function checkRemoved(root, row, removedOk) {
	const gone = Object.entries(JSON.parse(row.snapshot)).flatMap(([file, lines]) => {
		const now = new Set(linesOf(root, file));
		return lines.filter((l) => !now.has(l)).map((l) => `${file}: ${l}`);
	});
	if (!gone.length) return "";
	if (!String(removedOk ?? "").trim()) {
		throw new Error(`${gone.length} line(s) that were there when you claimed task ${row.id} are gone:\n${gone.slice(0, 15).join("\n")}\nPut them back and retry, or pass --removed-ok "<why>" only if the task requires changing or removing them.`);
	}
	// The verifier sees what was removed, not just the worker's reason.
	return ` | removed ${gone.length} line(s) (${removedOk}): ${gone.slice(0, 10).join("; ")}`;
}

export function add(project, agent, { title, detail = "", files = [], after = [] }) {
	checkAgent(agent);
	need(title, "--title");
	const root = rootOf(project);
	const clean = files.filter((f) => f.trim()).map((f) => projectFile(root, f));
	return write(project, (db) => {
		const same = all(db).find((r) => r.status !== "done" && r.title === title);
		if (same) throw new Error(`task ${same.id} already has this title (status=${same.status})`);
		const deps = after.filter((a) => String(a).trim()).map((a) => get(db, a).id); // only earlier tasks exist, so no cycles
		const { lastInsertRowid } = db.prepare("INSERT INTO tasks (title, detail, files, deps, added_by) VALUES (?, ?, ?, ?, ?)")
			.run(title, detail, JSON.stringify(clean), JSON.stringify(deps), agent);
		return show(get(db, lastInsertRowid));
	});
}

// Returns { task } on success or { task: null, retry, reason }. retry means working agents may unblock something.
export function claim(project, agent, { id, minutes, now = Date.now() } = {}) {
	checkAgent(agent);
	const until = lease(minutes, now);
	const root = rootOf(project);
	return write(project, (db) => {
		if (id !== undefined) get(db, id);
		const rows = all(db);
		const byId = new Map(rows.map((r) => [r.id, r]));
		const alive = (r) => r.status === "claimed" && (r.lease_until > now || filesOf(r).some((f) => touched(root, f, now)));
		const live = rows.filter(alive);
		const held = live.find((r) => r.owner === agent);
		if (held) return { task: show(held), reason: "you already hold this task; finish or release it first" };
		const busy = new Set(live.flatMap(filesOf).map(fileKey));
		const parked = (r) => new Set(r.history.match(/(?<=^\S+ release )[\w.-]+/gm)).size >= PARK_AFTER;
		// Without --id, never hand an agent back a task it released (that loops), nor one several agents gave up on.
		const wanted = rows.filter((r) => (r.status === "open" || (r.status === "claimed" && !alive(r)))
			&& (id === undefined ? !parked(r) && !r.history.includes(` release ${agent}: `) : r.id === Number(id)));
		const unmet = (r) => JSON.parse(r.deps).filter((d) => !["review", "done"].includes(byId.get(d).status));
		const pick = wanted.find((r) => !unmet(r).length && !filesOf(r).some((f) => busy.has(fileKey(f))));
		if (!pick) {
			const count = (s) => rows.filter((r) => r.status === s).length;
			const why = id !== undefined ? `task ${id} is not free` : wanted.length ? "open tasks are waiting on locked files or unfinished dependencies" : "nothing left for you";
			const stuck = rows.filter((r) => r.status === "open" && parked(r)).map((r) => r.id);
			const note = stuck.length ? `; parked, released by ${PARK_AFTER}+ agents: ${stuck.join(",")}` : "";
			return { task: null, retry: wanted.length > 0 && live.length > 0, reason: `${why}: open=${count("open")} claimed=${live.length} review=${count("review")} done=${count("done")}${note}` };
		}
		const note = pick.status === "claimed" ? `claim ${agent} (lock of ${pick.owner} expired)` : `claim ${agent}`;
		const snapshot = JSON.stringify(Object.fromEntries(filesOf(pick).map((f) => [f, linesOf(root, f)])));
		return { task: set(db, pick.id, { status: "claimed", owner: agent, lease_until: until, snapshot }, note) };
	});
}

// claim, polling while a working agent could still unblock a task.
export async function claimWait(project, agent, { wait = DEFAULT_WAIT, ...options } = {}) {
	const seconds = Number(wait);
	if (!(seconds >= 0 && seconds <= 3600)) throw new Error(`--wait must be 0 to 3600 seconds: ${wait}`);
	const deadline = Date.now() + seconds * 1000;
	for (;;) {
		const out = claim(project, agent, options);
		if (out.task || !out.retry || Date.now() >= deadline) return out;
		await new Promise((r) => setTimeout(r, Math.min(POLL_MS, Math.max(0, deadline - Date.now()))));
	}
}

export function renew(project, agent, id, { minutes, now = Date.now() } = {}) {
	checkAgent(agent);
	const until = lease(minutes, now);
	return write(project, (db) => set(db, mine(db, agent, id).id, { lease_until: until }, `renew ${agent}`));
}

export function done(project, agent, id, result, removedOk) {
	checkAgent(agent);
	need(result, "--result");
	return write(project, (db) => {
		const row = mine(db, agent, id);
		return set(db, row.id, { status: "review", lease_until: null, result: result + checkRemoved(rootOf(project), row, removedOk) }, `done ${agent}`);
	});
}

export function release(project, agent, id, why, removedOk) {
	checkAgent(agent);
	need(why, "--result");
	return write(project, (db) => {
		const row = mine(db, agent, id);
		const result = why + checkRemoved(rootOf(project), row, removedOk);
		return set(db, row.id, { status: "open", owner: null, lease_until: null, result }, `release ${agent}: ${result}`);
	});
}

export function verify(project, agent, id, pass, result) {
	checkAgent(agent);
	need(result, "--result");
	return write(project, (db) => {
		const row = get(db, id);
		if (row.status !== "review") throw new Error(`task ${row.id} is not in review: status=${row.status}`);
		if (row.owner === agent) throw new Error("the agent that did a task cannot verify it");
		const fields = pass ? { status: "done", checked_by: agent } : { status: "open", owner: null, checked_by: agent, result };
		return set(db, row.id, fields, `${pass ? "pass" : "reject"} ${agent}: ${result}`);
	});
}

export function list(project, status) {
	const db = open(project);
	try {
		return all(db).filter((r) => !status || r.status === status).map(show);
	} finally {
		db.close();
	}
}

// The instructions a worker gets, with its id and both paths already filled in.
export function brief(project, agent) {
	checkAgent(agent);
	const [script, root] = [fileURLToPath(import.meta.url), rootOf(project)].map((path) => path.replaceAll("\\", "/"));
	// These still expand or end the string inside double quotes, so the commands below would not be safe to run.
	if (/["`$]/.test(script + root)) throw new Error(`paths containing " \` or $ are not supported: ${root}`);
	const run = `node "${script}"`;
	const at = `--project "${root}"`;
	return `Task board (required). Your id is ${agent}.
- Get work: ${run} claim ${agent} ${at}
  Work only on the task it returns, and change only its listed files. If "task" is null and "retry" is true, run claim again, at most 2 more times. Then, or when "retry" is false, stop and report the reason.
- After each claim, read every listed file again before changing it; what you read earlier may be out of date. Change an existing file with edit, not write.
- The lock lasts 30 minutes. For longer work: ${run} renew ${agent} --id <N> ${at}
- If a command says the task is not yours, stop working on it and do not write its files.
- When finished: ${run} done ${agent} --id <N> --result "<command run and its real output>" ${at}
- When you cannot finish, or the task needs work that is not there yet: ${run} release ${agent} --id <N> --result "<why, and what you tried>" ${at}
  Do not do another task's work to get yours through.
- If done or release says lines are gone, put them back and retry. Pass --removed-ok "<why>" only when your task itself requires changing or removing them.
- New work you find: ${run} add ${agent} --title "<t>" --detail "<done check>" --files "<paths>" ${at}. Claim it before doing it.
- After done or release, claim again until "task" is null.`;
}

async function main(argv) {
	const { positionals: [cmd, agent], values: v } = parseArgs({
		args: argv, allowPositionals: true,
		options: {
			project: { type: "string" }, title: { type: "string" }, detail: { type: "string" }, files: { type: "string" }, after: { type: "string" },
			id: { type: "string" }, minutes: { type: "string" }, wait: { type: "string" }, result: { type: "string" }, status: { type: "string" },
			pass: { type: "boolean" }, reject: { type: "boolean" }, "removed-ok": { type: "string" }, history: { type: "boolean" }, help: { type: "boolean" },
		},
	});
	if (v.help || cmd === "help") return console.log(USAGE);
	const p = v.project;
	const id = () => need(v.id, "--id");
	const commands = {
		add: () => add(p, agent, { title: v.title, detail: v.detail, files: (v.files ?? "").split(","), after: (v.after ?? "").split(",") }),
		claim: () => claimWait(p, agent, { id: v.id, minutes: v.minutes, wait: v.wait }),
		renew: () => renew(p, agent, id(), { minutes: v.minutes }),
		done: () => done(p, agent, id(), v.result, v["removed-ok"]),
		release: () => release(p, agent, id(), v.result, v["removed-ok"]),
		verify: () => {
			if (Boolean(v.pass) === Boolean(v.reject)) throw new Error("verify needs exactly one of --pass or --reject");
			return verify(p, agent, id(), Boolean(v.pass), v.result);
		},
		list: () => {
			const tasks = list(p);
			const counts = Object.fromEntries(["open", "claimed", "review", "done"].map((s) => [s, tasks.filter((t) => t.status === s).length]));
			return { counts, tasks: tasks.filter((t) => !v.status || t.status === v.status) };
		},
		brief: () => brief(p, agent),
	};
	if (!Object.hasOwn(commands, cmd ?? "")) throw new Error(USAGE);
	const out = await commands[cmd]();
	// History is long; print it only on request.
	console.log(typeof out === "string" ? out : JSON.stringify(out, (key, value) => (key === "history" && !v.history ? undefined : value)));
}

if (process.argv[1] && pathToFileURL(process.argv[1]).href === import.meta.url) {
	main(process.argv.slice(2)).catch((error) => {
		console.error(String(error?.message ?? error));
		process.exit(1);
	});
}
