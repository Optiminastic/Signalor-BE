"""
The Growth Agent runtime, shared by the chat and by scheduled runs.

- ``registry``: the one tool table (name, kind, schema, handler).
- ``policy``: which tools a caller may use, decided in code before every call.
- ``model``: the model port (``ModelClient``) and its OpenRouter and scripted adapters.
- ``budget``: step, cost and time limits.
- ``transcript``: keeps what is sent to the model valid and bounded.
- ``loop``: the one agent loop; it knows nothing about requests or persistence.

See ``docs/implementation/PHASE_2_AGENT_RUNS.md``.
"""
