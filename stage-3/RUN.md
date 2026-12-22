# Exposure, stage 2

An HTTP service that tracks what an organization's deployments run, which advisories they are
exposed to, and which upgrades to make each day, with a dashboard for the operations team.
Python 3.12, standard library only.

## Run

From this folder:

```sh
docker build -t exposure . && docker run -e PORT=8080 -p 8080:8080 exposure
```

`GET http://localhost:8080/health` answers `200` once the service is ready. It starts empty:
`POST /_test/reset` sets up teams, deployments and tokens. The dashboard is at
`http://localhost:8080/dashboard`; it asks for the ops token.

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | port to listen on, on every interface |
| `DATA_DIR` | `/data` | directory of the journal |

State lives in the container's `/data`, so it survives `docker restart` and `docker kill` followed
by `docker start`, but not `docker rm`. To keep it longer, mount a volume there that the user
`exposure` can write to.

## Upgrade from stage 1

Export from the old service and import into the new one:

```sh
curl -fsS http://old-host:8080/_test/export -o fleet.json
curl -fsS -X POST --data-binary @fleet.json http://new-host:8080/_test/import
```

An import replaces everything the new service holds. A document it refuses changes nothing.

## Test

```sh
python -m unittest discover tests
```

`tests/stage_1_export.json` was made by the stage-1 service: an export, and the requests that led
to it with their answers.

## How it works

| File in `exposure/` | Holds |
|---|---|
| `http_server.py` | HTTP/1.1 on asyncio; hands each complete request to `Service.handle` |
| `api.py` | routes, callers, the order of checks, and retries |
| `dashboard.html` | the dashboard: one page with its own style and script |
| `views.py`, `refusals.py` | what answers look like |
| `validation.py` | the format of request bodies |
| `versions.py` | how each ecosystem writes and orders versions |
| `state.py` | the fleet, the tokens and the remembered responses, changed one journal entry at a time |
| `fleet.py` | releases, advisories, deployments, freezes and exposures |
| `planner.py` | which upgrades go on a plan |
| `journal.py` | the file that outlives the process, and export |
| `transfer.py` | consistency checks while restoring an exported journal |

**One request at a time.** A request is handled from start to finish on one thread, so concurrent
requests and retries need no locks.

**Versions.** `versions.order_key` turns the text of a version into a tuple that compares as the
ecosystem says, and is equal for two ways to write the same version. Rules compare tuples; records
keep the text. To add an ecosystem, add its function to `ECOSYSTEMS` and an option to the page.

**Durability.** Each accepted change, and each response an idempotency key stands for, is one line
appended to `journal.jsonl` before the response is sent. A start replays the file and works the
answers to accepted changes out again; refusals are stored as they were sent. The write survives
the process being killed at any point. It is not forced to the disk, so a power failure of the host
may lose the last moments. A reset or an import writes a new file and renames it into place. Tokens
are stored as SHA-256 digests.

**Refusals and keys.** A refusal is remembered under its `Idempotency-Key` like any other response,
including one for an invalid body or an unknown id. Only `401` and `403` are not.

**Export** is the journal wrapped in one JSON document with a digest. Import checks the digest,
then validates each entry against a separate replay of the history so far, including scan
deltas, stored plans and replies. Only a complete replay replaces the journal and live state.
The digest checks integrity, not who created the document.

**Stage-1 history.** The entries of a stage-1 document stay as they are. A marker after them says
where this service took over. Replay reads the entries before it as changes to plain packages and
answers them as stage 1 did, without `ecosystem`, so old responses are repeated exactly, also
after a restart or another export. A stage-1 `/data` directory is taken over the same way.

**Plans.** An upgrade is worth the weight it saves over the next 14 days, less that of exposures it
would newly open. The planner fills one slot after the other with whatever saves the most on top of
the slots before it: a plain upgrade, or one release of another package for every deployment it
helps. When a plan with free slots would have to make an upgrade that does more harm than good (§1,
rule 4), it fills those slots with upgrades between unaffected releases instead, if there are
enough of them. What it works out about releases and deployments is kept until the feed or a scan
changes it, and is never part of a journal or export.

**Dashboard.** The page reads `GET /summary` and `GET /exposures` with the token in its field, which
it keeps in memory only. It shows nothing until both succeed and clears everything when one fails.
A newer read cancels an older one. Its `Content-Security-Policy` allows requests to this service
only.
