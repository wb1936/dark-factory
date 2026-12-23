# FOUNDRY V10

Will Bird | Dark Factory | Exposure track | Post-deadline demonstration, 22 December 2026

FOUNDRY is a ten-agent software factory built with BAND, Pi and Oppi. This repository brings together the factory, the four versions of Exposure it produced and the evidence from the V10 run.

I believed I could come up with a 10 agent workflow which would be the most optimal for creating the intended software.

Exposure helps a team decide what to patch when it can't upgrade everything today. If a scan arrives on Friday with data from Monday, you can ask two different questions. What was exposed on Monday? What did the team know when it made Monday's plan?

![Exposure dashboard showing the reviewer's test fleet on day 30](evidence/dashboard.png)

## What the agents delivered

After one dispatch in BAND, the agents completed all four stages in 3 hours and 34 minutes across 12 commits. The final build passed 32/32 supplied checks, 49/49 unit tests and 8/8 independent behavior suites. These are results from the V10 run, not an official judging score.

## How to read this repository

Start with [Stage 4](stage-4/) for the complete application. Its [RUN.md](stage-4/RUN.md) explains how to build and run it with Docker. Each earlier version runs independently, so you can compare what changed as the requirements grew.

- [Stage 1](stage-1/): fleet tracking and daily patch plans
- [Stage 2](stage-2/): package ecosystems and the dashboard
- [Stage 3](stage-3/): dependencies and historical views
- [Stage 4](stage-4/): corrections, late scans, accepted risk and failed upgrades

For the factory design and the reasons behind it, see [FACTORY.md](FACTORY.md). The [mandates](mandates/) describe each agent's job, and the [setup notes](factory/SETUP.md) cover the runtime.

The [verification reports](evidence/) show what passed at each stage. [Model usage](usage.json) and the [presentation](presentation.pdf) cover the cost and results. The [evidence index](evidence/README.md) lists the accepted commits and verification limits. The [full BAND transcript](room.json) is the unchanged session export.
