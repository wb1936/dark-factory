# Exposure, stage 3

An HTTP service for tracking software, tracing exposure through dependencies and planning
compatible upgrades across a fleet. Operations can also read earlier fleet states.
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

## Upgrade from stage 1 or 2

Export from the old service and import into the new one:

```sh
curl -fsS http://old-host:8080/_test/export -o fleet.json
curl -fsS -X POST --data-binary @fleet.json http://new-host:8080/_test/import
```

An import replaces everything the new service holds. A document it refuses changes nothing.
Older releases have no requirements. Retrying an old request with its key repeats the original
status and body, not a response in the new format. Keep exports private: they contain fleet
history and token digests. The test control endpoints are unauthenticated; use a trusted network.

## Dependencies and history

A feed can send `POST /releases` with, for example:

```json
{"package":"app","ecosystem":"heron","version":"2.0","day":3,
 "requires":[{"package":"lib","range":{"introduced":"1.1","fixed":"2"}}]}
```

This release needs `heron lib` in `[1.1, 2)`. The field is optional on input, and an empty list
in a new release response when omitted. Requirements do not prevent a scan reporting a broken
installation. Each exposure's `via` lists the installed roots that reach its package, even
through an unsatisfied edge. A cycle without a route from a root has an empty list.

Use `?as_of=3` on `GET /summary`, `GET /exposures` or `GET /deployments/{id}` for the end of
day 3. Exposure filtering and pagination still apply. The current day includes every change
accepted so far, and another change that day can alter its answer. A plan alone is not a scan.
The latest accepted day is the upper bound. The lower bound is zero for a new fleet or direct
stage-1 import. A stage-2 import sets it to the latest day accepted by stage 2, not a future
freeze endpoint or a refused request's day. A stage-3 transfer preserves this bound.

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
| `fleet.py` | installed release graph, deployments, historical views and exposure lifetimes |
| `planner.py` | dependency-free plans and planner dispatch |
| `bundles.py` | simultaneous upgrades, shared slots and dependency-aware plan validation |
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

**History.** Journal markers distinguish stages, including an upgrade through both earlier
services. A restart rebuilds the same indexes as a live run. The first change on a new day to
a deployment's inventory, open exposures or configuration captures its prior view; same-day
changes update the live view. Binary search selects a snapshot even for large gaps between
days. Exploitation and overdue flags use the requested day. Opening dates are shared only when
the advisory and day match. The dashboard continues to show the latest state.

**Plans without requirements.** An upgrade is worth the weight it saves over the next 14 days, less that of exposures it
would newly open. The planner fills one slot after the other with whatever saves the most on top of
the slots before it: a plain upgrade, or one release of another package for every deployment it
helps. When a plan with free slots would have to make an upgrade that does more harm than good (§1,
rule 4), it fills those slots with upgrades between unaffected releases instead, if there are
enough of them. What it works out about releases and deployments is kept until the feed or a scan
changes it, and is never part of a journal or export.

**Plans with requirements.** Each installed package can stay at its scanned version or move
to a newer, available release. Release masks encode both outgoing requirements and constraints
from clients. Fixing one target narrows its neighbours' choices; if a neighbour cannot stay,
the planner branches on its remaining choices, including client versions that drop a
requirement. This checks only requirements incident to upgraded packages. Cycles can be
upgraded together. The search remembers equivalent failed subproblems, but has exponential
worst-case cost on highly constrained graphs.

If all fixes fit together without introducing exposures, no ranking is necessary. Otherwise
the planner groups identical shareable bundles and ranks them by today's net risk reduction
per slot, including the cost of new exposures on helpers. It can fill remaining slots with
safe alternatives instead of opening worse exposures. With spare capacity it searches again
for any additional legal closing set, taking the actual targets and already shared slots into
account. A transfer checks feasibility and spare capacity independently of ranking. These
policies do not claim optimal quarter loss.

**Dashboard.** The page reads `GET /summary` and `GET /exposures` with the token in its field, which
it keeps in memory only. It shows nothing until both succeed and clears everything when one fails.
A newer read cancels an older one. Its `Content-Security-Policy` allows requests to this service
only.
