"""
The agent's "brain": one map of what the Growth Agent runs, what it can do, what it
is told at the start of every turn, what it can read, and which outside tools it uses.

Built for the owner, from the same code the agent itself uses (the routine catalogue,
the tool table, the brand block, memory, the dashboard areas), so the map can never
describe an agent that does not exist.

- ``nodes``: one builder per column of the map.
- ``map``: joins the columns, adds the links between them.
"""
