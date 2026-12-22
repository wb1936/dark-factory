# Exposure, stage 1

An HTTP service that tracks what an organization's deployments run, which advisories they are
exposed to, and which upgrades to make each day. Python 3.12, standard library only.

## Run

From this folder:

```sh
docker build -t exposure . && docker run -e PORT=8080 -p 8080:8080 exposure
```

`GET http://localhost:8080/health` answers `200` once the service is ready. It starts empty:
`POST /_test/reset` sets up teams, deployments and tokens.

| Variable | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | port to listen on, on every interface |
| `DATA_DIR` | `/data` | directory of the journal |

State lives in the container's `/data`, so it survives `docker restart` and `docker kill` followed
by `docker start`, but not `docker rm`. To keep it longer, mount a volume there that the user
`exposure` can write to.

## Test

```sh
python -m unittest discover tests
```

## How it works

| File in `exposure/` | Holds |
|---|---|
| `http_server.py` | HTTP/1.1 on asyncio; hands each complete request to `Service.handle` |
| `api.py` | routes, callers, the order of checks, and retries |
| `views.py`, `refusals.py` | what answers look like |
| `validation.py`, `versions.py` | the format of request bodies and versions |
| `state.py` | the fleet, the tokens and the remembered responses, changed one journal entry at a time |
| `fleet.py` | releases, advisories, deployments and exposures |
| `planner.py` | which upgrades go on a plan |
| `journal.py` | the file that outlives the process, and export |
| `transfer.py` | consistency checks while restoring an exported journal |

**One request at a time.** A request is handled from start to finish on one thread, so concurrent
requests and retries need no locks.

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

**Plans.** For each exposed package that can be upgraded today, the planner picks the release that
leaves the least weight behind over the next 14 days, counting exposures the upgrade would newly
open, and ranks upgrades by the weight they save. When a plan with free slots would be forced to
make an upgrade that does more harm than good (§1, rule 4), it fills the slots with upgrades
between unaffected releases instead, if there are enough of them.

Plans reuse the same release options and scores across deployments that run the same package
and version with identical fix-by dates. Scores expire when the horizon changes their value.
Feed and inventory changes invalidate the inputs; windows and criticality are read each day.
These caches are never part of a journal or export.
