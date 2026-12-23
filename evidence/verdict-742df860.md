# S4A `#40` Independent Verdict: PASS

- **Commit:** `742df86074b12c98515492abcd210a378d2270a5` (clean `band-work/result` `main`)
- **Stage-4 tree:** `c143354b875c26fb24d540953464816ba3b12cbd` (28 files added under `stage-4/` only)
- **Frozen trees unchanged (before & after):**
  - `stage-1`: `5e5a84adac0f9e91dc8fb5e3b386252e6c8ffb13`
  - `stage-2`: `51facec13eab0dae516a9e1016c5d1107fb36e83`
  - `stage-3`: `5d7ec60fc01d07cf7d6be003f12cb8c9bc8ca8b6`
- **Kickoff repo (`starfield-buildathon-2026`):** clean (`git diff --ignore-cr-at-eol --stat` empty)
- **Blocking defects:** `0`

## Isolated Harness (`s4-01`)
Command (from `E:/FoundryRunV10/work/starfield-buildathon-2026`):
`python -X utf8 ../windows_harness.py run --track exposure --repo E:/FoundryRunV10/work/band-work/result --stage 4 --mode isolated --out E:/FoundryRunV10/work/band-work/checks/s4-01`
- Report: `E:/FoundryRunV10/work/band-work/checks/s4-01/report.json` (`run_id`: `8fad4fb210d443ec8ec1cbdf932fb40a`, `state`: `completed`, `highest_contiguous`: `4`)
- `stage 1`: `pass` (`8/8`, `leaks: 0`, `fabrications: 0`)
- `stage 2`: `pass` (`12/12`, `leaks: 0`, `fabrications: 0`)
- `stage 3`: `pass` (`6/6`, `leaks: 0`, `fabrications: 0`)
- `stage 4`: `pass` (`6/6`, `leaks: 0`, `fabrications: 0`)
- `suite_digest`: `df574d5343d62291fa747ebc276e1d543d053d8af6b5df0ca08acf1d20bd4b07`
- Note: shipped sample suite is only a portion of hidden judging tests.

## Clean-Snapshot Unit Tests
- `E:/FoundryRunV10/work/band-work/checks/s4-review/unittest-742df860.txt`: `49/49 OK` in `1.388s` (`UNITTEST_EXIT=0`).

## Frozen Stage-3 (`9d323a54`) -> Stage-4 (`742df860`) Migration & `phase_m3`
- `migrate-phase-a-9d323a54.txt`: `3044B` export (`5.3ms`), `9` captured replies, `floor_day=10`.
- `migrate-bcde-742df860.txt`:
  - Phase B: double import `204` (`70.4ms`, repeat `60.2ms`), `9/9` byte-eq legacy replays, `as_of=0/3` OK, `known`/scan floor=`10`.
  - Phase C: Stage-4 amend/accept/late-exploit/late-scan continuation & dual gate (`as_of=6&known=13 -> 0`, `known=14 -> 1`) OK.
  - Phase D: `E4` `4322B` (`4.4ms`), alt-reset + reimport `76.3ms`, `x-ops 401`, `SIGKILL` restart `0.44s`, floor=`10` persisted, `9+4` byte-eq.
  - Phase E: forged invalid doc `422` atomic; `DATA_DIR` holds only `journal.jsonl` (`4499B`, no `journal.jsonl.new`).
- `migrate-m3-742df860.txt`: reused `s3-review/E3-migrated.json` (`145.0ms`), `as_of_floor=10` independent of `known/scan_floor=14`, `as_of` validated before `known`, `accepted_until=null`.

## Independent Spec, Oracle & Persona-Lab Probes (`probes_s4.py`)
- `probes-s4-742df860.txt` / `.json`: `8/8 PASS` (`PROBES_EXIT=0`)
  1. `S4-amendments-withdrawals`: `amended_day`/`withdrawn_day`, dynamic read-day severity `fix_by`, idempotency, withdrawal closure, W3/X3 precedence (`404` path, `422` body, `409 stale_time`, `409 withdrawn`).
  2. `S4-late-exploits-since`: `since` bounds, `409 before_publication`, dual arrival+`since` gate on `as_of`/`known`, default `since=day`.
  3. `S4-late-scans-and-moments`: 14-day late scan window, non-scan `stale_time`, continuous `opened_day` bridge+break, identical full-scan retention, same-day acceptance order, `last_scan_day=20`.
  4. `S4-known-cutoffs`: `known` param/auth precedence, acceptance-prefix cutoff (`10->10, 15->8, 20->6`), same-day A/B/C/D arrival cut.
  5. `S4-known-gap-and-accept-cut`: Fixture A gap split (`opened_day 0->4`, `fix_by 7->11`), Fixture E (`10/7->422`, `7/7 au=9`, `10/10 au=15`, reopen `au=15`, `16 au=null`).
  6. `S4-acceptances-and-planner`: auth/`404`/`409`/`422`, overlap max-`until`, exploited+open+`weight=0`, Rule 4 unaccepted `sev=0`, close/reopen persistence, failed-plan non-mutation.
  7. `S4-shared-dep-asymmetric-accept`: E5 asymmetric shared-dep acceptance (`d1`-acc/`d2`-active and `d2`-acc/`d1`-active, `slots=2`).
  8. `S4-persona-lab` (synthetic, not human feedback):
     - **Feed**: amends severity & withdraws; flags late exploit (`day=11, since=5`) and expects `409 withdrawn` on subsequent ops — observed OK.
     - **Scanner**: submits late scan within 14-day window; expects `last_scan_day` = max scan day and non-scan `stale_time` intact — observed OK.
     - **Team**: attempts to accept another team's deployment (`404`) and own open exposure (`201`, persists across reopen) — observed OK.
     - **Ops**: inspects `as_of=5&known=10` (`exploited_open=0`) vs `known=11` (`1`), acceptance active vs expired, and accepted row in `/dashboard` (`accepted through day 50`, `small.late=0`, `open=1`, `overdue=0`, `risk=0`) — observed OK.

## Playwright Chromium `/dashboard`
- `browser-s4-742df860.txt`: `ok: true`, `external_requests: 0`, `page_errors: 0`, `console_errors_incl_expected_401: 5` (5 expected 401 checks).
- `browser-race-s4-742df860.txt`: `ok: true`, stale `wren`-vs-`heron` & valid-after-bad-token races green, `phone_overflow_px: 0`, `external_requests: 0`.
- `browser-accepted-742df860.txt`: `ACCEPTED_UI_OK` (`accepted through day 50`, `small.late=0`, `open=1`, `risk=0`, `overdue=0`, `phone_overflow<=1`).
- Visually inspected `01-initial.png`, `04-filter-heron.png`, `06-phone-390x844.png`, `07-accepted-desktop.png`, `08-accepted-phone.png` — clean, zero overlap/clipping/misleading late labels.

## In-Container 180k-Exposure Perf (`--cpus=2 --memory=3g`, loopback)
- `perf-known-742df860.txt` (6 waves, late `since=10` day 17, amend day 31, accept `[44,50]`, 30 late scans worst `8.9ms`):
  - `S4_ASOF_BURST summary?`: `2.4 / 55.9 / 92.9ms` (`over1s=0`)
  - `S4_ASOF_BURST exposures?ecosystem=wren&`: `1.4 / 37.4 / 64.0ms` (`over1s=0`)
  - `S4_ASOF_BURST exposures?limit=500&`: `3.9 / 97.5 / 189.2ms` (`over1s=0`)
  - `S4_KNOWN_BURST summary(as_of=10,known=10..51)`: `3.0 / 38.3 / 75.0ms` (`over1s=0`)
  - `S4_KNOWN_BURST exposures_500(as_of=10,known=10..51)`: `4.1 / 97.9 / 187.0ms` (`over1s=0`)
  - Export/import: `673426B`, export `11.4ms`, import `774.1ms`
- `perf-overlay-742df860.txt` (300 deps × 600 advs = 180k exp, 300 distinct accepted pairs, 100 overlapping, day-30 flag `since=24`, day-35 amend `75->95`):
  - `S4_OVERLAY_BURST as_of(300pairs,d=6..55)`: `4.0 / 107.3 / 224.3ms` (`over1s=0`)
  - `S4_OVERLAY_BURST known_eq(300pairs,d=6..55)`: `6.5 / 106.1 / 201.5ms` (`over1s=0`)
  - `S4_OVERLAY_KNOWLEDGE_GATE OK` (`as_of=24 known=29 vs 30`) & `S4_OVERLAY_OVERLAP_UNTIL OK`
- `perf-plan-742df860.txt` (staggered `until=2+d%50`, rotating windows, 14 slots, 300 pairs, 180k exp):
  - `S4_STAGGERED_PLAN`: `accepted=50`, `min/max_upg=1536/1548`, `71.5 / 312.8 / 469.2ms` (`wall=469.3ms`, `over1s=0`)
  - Export/import/retry: `1972026B`, export `75.2ms`, import `2437.0ms`, retry `1.6ms`
- `docker-stats-742df860.txt`: `74.26MiB / 3GiB (2.42%)`, `1 PID`.

## Cleanup & Gaps/Limits
- Removed `s4-rev-01`, temp images (`exposure-s3-mig:9d323a54`, `exposure-s4-rev:742df860`), and snapshot dirs; `docker ps` shows only `buildx_buildkit_desktop-linux`.
- **Gaps/limits:** hidden judging suite not run; dense 54k-scan Stage-3 -> Stage-4 import not independently rerun (writer reported `5477ms` on `25a9558`); `perf_s4.py` uses `d000..d299` × `600` advisories = 180k exposures (not 180k deployments); exact bundle search remains exponential in pathological worst cases not covered by `W(k)` / staggered 14-slot tests.
- **Note:** zero blocking defects found; ready for Stage 4 acceptance/freeze and final release report.
