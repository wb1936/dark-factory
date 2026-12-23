# FOUNDRY V10: How the factory worked

## What I wanted the lead to do

In the earlier runs, my lead would hand out a few jobs and then have very little to do. So I made it responsible for checking that the other agents were actually making progress. That helped until an error brought an entire run to a halt. The lead could see something was wrong, but it didn't have the tools or the authority to diagnose and fix it.

For V10, I wanted the lead to spend most of its time on what happens after it hands out the work. Who's stuck? Who's free to help? If an agent stops responding, can someone else safely take over? The aim was for the factory to recover from problems like that without me having to step in.

## Why these agents

**Orchestrator: GPT 6.3 Astra (high).** Astra had just come out and was one of the most capable models I could use. I figured I'd get the most out of it by putting it in charge of the decisions that shape everyone else's work. I chose high effort because I wanted it to be able to work through problems while keeping an eye on the other agents.

**Builder: Claude Opus 5.6 (xhigh).** Opus 5.6 came out while I was working on the factory. I wanted one strong model to take the lead on implementation, and I liked Opus for the frontend work too.

**Researcher: Gemini Neon (xhigh).** I'd seen good evidence that Neon could speed up existing software. People on X were saying much the same thing, and it matched my experience. I wanted it looking for improvements the Builder could use without having to rewrite unrelated parts of the app.

**Reviewer: Gemini Helium (medium).** I'd originally planned to use GPT 6.2 Sol. Then Helium came out, and I kept hearing how quickly it could review code and how good it was at spotting problems. I often pair a reviewer with a fixer in my own development. It helps keep the code manageable, and they can investigate bugs while the Builder carries on working.

**Fixer: GPT 6.3 Astra (xhigh).** I picked Astra again because I rate it highly for both capability and cost per completed task. For a difficult fix, I'm more interested in what it costs to get the problem solved than what a single call costs.

**Comms: DeepSeek V4.1 Flash Ultrafast (high).** I already use my [`$subagent-feed`](https://github.com/wb1936/skills/tree/603e60809bea9bcdab92c03b54b53730a8a30d4d/subagent-feed) skill to keep agents up to date with each other's findings. It works well for me, so I put DeepSeek in charge of the feed and any follow-up the agents weren't handling directly. V10 used the local version of the feed, without a separate model scoring relevance.

**Swarm: four Amazon Ergo 1.0 Ultrafast agents (high).** I wanted to try giving the lead four extra agents it could put to work on separate questions in parallel. My [`$task-board`](https://github.com/wb1936/skills/tree/603e60809bea9bcdab92c03b54b53730a8a30d4d/task-board) skill lets each agent claim a task and lock its evidence files so nobody else writes over them. Those locks don't grant permission to edit the app. I used OpenGateway for both the swarm and Comms because I've found it very good value for money.

I also adapted two other skills from [my GitHub repo](https://github.com/wb1936/skills) directly into the agents' instructions. The Builder used a version of [`$qualverloop`](https://github.com/wb1936/skills/tree/603e60809bea9bcdab92c03b54b53730a8a30d4d/qualverloop) to identify a weakness, improve it and check the result. The Reviewer used a version of [`$persona-lab`](https://github.com/wb1936/skills/tree/603e60809bea9bcdab92c03b54b53730a8a30d4d/persona-lab) to test the app from different users' perspectives.

## Why Pi, Oppi and ACP

**Pi** is my everyday coding harness. I love how simple it is to build on. It's also one of the cheaper harnesses I've seen on the Harness Leaderboard while still performing well.

**[Oppi](https://github.com/huggingface/oppi)** caught my attention because of how well it did on that leaderboard. The team looked at where agents had failed and built a Pi extension that replaces its four default tools and system prompt. Bash commands get a 300-second timeout by default. Long outputs keep the beginning and end, with the full result saved to a file. After an edit, the agent sees the changed lines and line numbers instead of just a success message.

Those changes made sense to me for a long run. If a build fails, I want the agent to see the error without having to run the build again. That's why I tried Oppi here. I didn't run V10 without it, so I can't say how much difference it made.

**ACP.** I used OpenMA's existing [`@openma/pi-acp`](https://www.npmjs.com/package/@openma/pi-acp/v/0.1.9) adapter to connect Pi to BAND on Windows. I built [a wrapper around it](factory/runtime/seat.mjs) so each agent could have its own Pi profile, stick to its assigned model and reasoning effort, and report usage back to BAND. That let me use the models I'd already signed in to through Pi.

After V10, I took the parts of that wrapper I wanted to reuse and turned them into `pi-band`. It includes the seat launcher, supervisor, usage reporting, task board and feed. The [original runtime](factory/runtime/) is the one we used for this run. I prepared the standalone version separately for `github.com/wb1936/pi-band`. It wasn’t part of V10 and you don’t need it to run Exposure.

## How to set it up

Use a fresh Windows environment with Git Bash, BAND Desktop, Node 24, Python 3.12, Docker and Chromium through Playwright. Use a clean kickoff checkout, an empty result repository and fresh Pi profiles. Give each seat its own temporary storage. The V10 machine didn't isolate that properly.

Follow [the setup notes](factory/SETUP.md) to map the paths and seat names. The runtime used Pi 1.10.0 and OpenMA ACP 0.1.9. Supply your own provider access, bridges and Oppi package. The Windows changes are in `factory/runtime/OPPI-PATCHES.md`. Oppi's source and full system prompt aren't bundled.

Put all ten seats in one private room and check their models and effort levels. Adapt the paths and handles in [the original dispatch](factory/dispatch.txt) for a new run, then send the task to the lead once. The lead opens one specification at a time. Every new assignment includes the full task and current spec. Only one agent can write product code at a time. The Reviewer checks the exact commit independently. The lead freezes it before opening the next stage.

## What happened during the run

Stage 1 passed all eight supplied checks. Helium still blocked it. In a burst of 50 planning requests, 25 took longer than a second. The service also accepted an impossible history on import. The Fixer reused planning inputs and checked histories before accepting them. In the reviewer's repeat run, peak latency fell from 2,045 ms to 37.8 ms. Those are measurements from two runs, not a guarantee.

While Pi was running, the supervisor woke the lead after 150 seconds of inactivity. The lead could use the supervisor to block new tool calls from a stalled seat. The lead could cancel unacknowledged work only after confirming no active writes and a clean original revision. During Stage 3 it held the Builder and rejected an optional task. The Fixer already owned the implementation and wrote Stages 3 and 4. Near the end the lead noticed the Reviewer had gone idle and asked it to finish only the outstanding checks.

The Builder reported overwriting and removing an unrelated `q.py` in a shared temporary directory. I don't know of a recovered copy. One review acknowledgement arrived with the preparation results, and I couldn't confirm another task was acknowledged before editing. I'd enforce separate scratch space and record acknowledgements before allowing edits.

## What the extra agents contributed

**Research changed how the app chose upgrades.** An upgrade can fix one problem and introduce another. In Stage 1, Neon compared ways to account for that trade-off. The Builder credited the research in BAND and used several ideas in `d1b46c6`, including a bigger penalty for introducing a problem that no newer release could fix. It also tried weighting the likelihood of exploitation and found no benefit in its own tests, so it left that out.

**A scout's finding became a regression test.** Stage 3 added a `requires` field to releases. Scout 4 pointed out that replaying an old Stage 2 request should still give the original answer, without that field. A new release with no dependencies should return `requires: []`. Comms recorded the finding in the feed (`pmxz8w9oa2qjn`), and Helium confirmed it added both cases to the migration checks.

**The lead challenged a scout's numbers.** In Stage 4, Scout 1 worked out how to adjust shared risk totals for individual accepted risks. The lead agreed with the calculation but rejected the workload description: 180,000 exposures meant 300 deployments with 600 advisories each, not 180,000 deployments. The Fixer's [implementation](stage-4/exposure/fleet.py) in `25a9558` used the shared totals approach. The [reviewer's report](evidence/verdict-742df860.md) records the workload it actually tested.

## Time and cost

On 22 December 2026, the single dispatch went out at 19:42:36 UTC. The lead posted its final report at 23:16:44 UTC, 3 hours and 34 minutes later. Pi recorded 2,400,919 output tokens across 44 sessions.

| Role | Pi estimate (USD) |
| --- | ---: |
| Orchestrator | $128.06 |
| Builder | $20.59 |
| Researcher | $0.00 |
| Reviewer | $10.27 |
| Fixer | $56.00 |
| Comms | $2.94 |
| Four scouts combined | $5.82 |
| **Total** | **$223.69** |

The lead alone accounted for more than half the estimate. All four scouts together came to $5.82. These are Pi's estimates, not a bill. Neon recorded $0, which doesn't establish that it was free. I calculated the total before rounding each row. See the [per-seat figures](evidence/seat-usage.json) for the underlying numbers.
