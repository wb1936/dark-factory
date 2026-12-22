# Exposure, stage 4

An HTTP service for tracking software, tracing exposure through dependencies and planning
compatible upgrades across a fleet. Operations can compare corrected history with the
information available when a decision was made.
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

## Upgrade from stage 1, 2 or 3

Export from the old service and import into the new one:

```sh
curl -fsS http://old-host:8080/_test/export -o fleet.json
curl -fsS -X POST --data-binary @fleet.json http://new-host:8080/_test/import
```

An import replaces everything the new service holds. A document it refuses changes nothing.
Stages 1 and 2 have no release requirements. Stage 3 retains its requirements and historical
views. Retrying an old request with its original key and current caller token repeats the original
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

## Corrections and accepted risk

Use the caller's bearer token and a fresh `Idempotency-Key` for each change. The following are
examples of individual requests, not a bootstrap sequence:

| Caller | POST path | Example JSON body |
|---|---|---|
| Feed | `/advisories/A1/amendments` | `{"day":12,"severity":85}` |
| Feed | `/advisories/A1/exploited` | `{"day":15,"since":10}` |
| Feed | `/advisories/A1/withdrawal` | `{"day":18}` |
| Team owning `d1` or ops | `/acceptances` | `{"day":12,"deployment_id":"d1","advisory_id":"A1","until":16}` |

An amendment can replace the ranges, severity or both. An exposure that remains open keeps
its opening day but takes its deadline from the severity on the day being read. Withdrawal
ends coverage. An acceptance covers a deployment/advisory pair through its `until` day,
including a reopening during that period. Overlaps use the latest covering end day. An
accepted exposure still counts as open and may be exploited; it is not overdue, adds no risk,
and does not require a fix in that day's plan. It may participate in a compatible bundle.

Scans may arrive up to 14 days late. They replace the inventory at their effective moment,
not at receipt. A later scan still controls the inventory from its own date, but an earlier
correction can move an exposure's opening and deadline. Even an unchanged report is a scan.
Plans are recommendations: absent a new scan, a failed deployment still runs the old version.

- `GET /summary?as_of=10` uses all corrections received so far.
- `GET /summary?as_of=10&known=12` uses only the prefix before the first accepted request
  dated after day 12. A day-15 flag backdated to 10 affects the first answer, not the second.
  The same options work on `/exposures`. `known` requires `as_of <= known <= latest day`.
  Deployment reads take `as_of` only.
- A stage-3 import sets the earliest allowed `known` and new scan day to the highest accepted
  day in that export. This is separate from the `as_of` lower bound. The moving 14-day scan
  limit still applies. A stage-4 export preserves both historical bounds.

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
| `timeline.py` | historical views, knowledge cutoffs and ordered replay after late scans |
| `planner.py` | fast path without dependencies or acceptances, and planner dispatch |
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

**History.** Journal markers distinguish stages, including successive upgrades through earlier
services. A restart rebuilds the same indexes as a live run. The first change on a new day to
a deployment's inventory, open exposures or configuration captures its prior view; same-day
changes update the live view. Binary search selects a snapshot even for large gaps between
days. The journal stores scan differences against the inventory at receipt. Replay expands
these into full reports before applying them in `(day, acceptance order)`. A late insertion
replays only the affected deployment's suffix, including intervening feed revisions. The
first correction for a deployment on a new arrival day retains its previous 14-day suffix for
`known`. Exploit discovery and effective dates are checked separately. Identical sets of open
exposures can share a base risk tally; accepted pairs are deducted per deployment.

**Plans without requirements or acceptances.** An upgrade is worth the weight it saves over
the next 14 days, less that of exposures it would newly open. The planner fills one slot after the other with whatever saves the most on top of
the slots before it: a plain upgrade, or one release of another package for every deployment it
helps. When a plan with free slots would have to make an upgrade that does more harm than good (§1,
rule 4), it fills those slots with upgrades between unaffected releases instead, if there are
enough of them. What it works out about releases and deployments is kept until the feed or a scan
changes it, and is never part of a journal or export.

**Plans with requirements or acceptances.** Each installed package can stay at its scanned version or move
to a newer, available release. Release masks encode both outgoing requirements and constraints
from clients. Fixing one target narrows its neighbours' choices; if a neighbour cannot stay,
the planner branches on its remaining choices, including client versions that drop a
requirement. This checks only requirements incident to upgraded packages. Cycles can be
upgraded together. The search remembers equivalent failed subproblems, but has exponential
worst-case cost on highly constrained graphs.

If all fixes fit together without introducing exposures, no ranking is necessary. Otherwise
the planner groups identical shareable bundles and ranks them by today's net risk reduction
per slot, including the cost of new exposures on helpers. Deployment-specific acceptance
expiries change both the required fixes and the savings. A zero-severity unaccepted exposure
still counts for closure. The planner can fill remaining slots with
safe alternatives instead of opening worse exposures. With spare capacity it searches again
for any additional legal closing set, taking the actual targets and already shared slots into
account. A transfer checks feasibility and spare capacity independently of ranking. These
policies do not claim optimal quarter loss.

**Dashboard.** The page reads `GET /summary` and `GET /exposures` with the token in its field, which
it keeps in memory only. It shows nothing until both succeed and clears everything when one fails.
A newer read cancels an older one. Its `Content-Security-Policy` allows requests to this service
only.
