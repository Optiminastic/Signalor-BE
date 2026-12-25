"""
Agent runs: the Growth Agent working on its own (see ``docs/implementation/PHASE_2_AGENT_RUNS.md``).

- ``routines``: the built-in routine catalogue and each brand's routine rows.
- ``context``: the system prompt and goal a run starts from.
- ``recap``: the routine's last run and what the owner did with its tasks, for the next run.
- ``scheduler``: queues due routines (one run per routine per day) and manual starts.
- ``runner``: claims a queued run, drives the shared loop, records steps, verifies, finalizes.
- ``recovery``: fails runs a dead worker left running.
"""
