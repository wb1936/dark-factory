# FOUNDRY V10 evidence

On 22 December 2026 the lead received one dispatch at 19:42:36 UTC and posted its final report at 23:16:44 UTC. This was a post-deadline demonstration. The [presentation](../presentation.pdf) shows the run, [FACTORY.md](../FACTORY.md) explains the decisions, and [Stage 4](../stage-4/RUN.md) is the final app.

## Accepted revisions

| Stage | Freeze (UTC) | Git revision | Supplied isolated checks |
| --- | --- | --- | ---: |
| 1 | 20:54:28 | `caeedd82` | [8/8](s1-02.json) |
| 2 | 21:53:26 | `731f1224` | [20/20](s2-01.json) |
| 3 | 22:30:18 | `9d323a54` | [26/26](s3-01.json) |
| 4 | 23:15:18 | `742df860` | [32/32](s4-01.json) |

The counts are cumulative. The final 32 include the earlier stages. The [independent verdict](verdict-742df860.md) also records 49 unit tests and eight behavior suites, plus checks that were not repeated. Its original local paths refer to the reviewer’s machine, not files distributed here. The [dashboard screenshot](dashboard.png) comes from that review. Hidden tests and competition scoring were not available.

## What can be checked

- Compare the four reports with the Git history. For example, `git diff --exit-code 9d323a54 742df860 -- stage-1 stage-2 stage-3` checks that the last stage did not change the first three.
- The [audit summary](verification.txt) records the transcript digest, handoff IDs and freeze receipts. The original export contained 8,484 events, including one human dispatch. The [full export](../room.json) is unchanged. The summary does not establish official eligibility.
- [Usage by model](../usage.json) and [usage by seat](seat-usage.json) come from Pi session records. The cost figures are estimates, not provider invoices.
- [Factory setup](../factory/SETUP.md) lists dependencies and what is not bundled. The original integration is included here; the later standalone `pi-band` package is a separate project.

The run had process exceptions, including a reported shared temporary-file overwrite and removal. See [the run account](../FACTORY.md#what-happened-during-the-run) before attempting to reproduce it. Use a disposable environment with filesystem isolation.
