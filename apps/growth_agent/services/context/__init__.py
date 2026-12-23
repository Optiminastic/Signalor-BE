"""
What the Growth Agent knows about the rest of the Signalor dashboard.

Each dashboard area (AI visibility, Prompt Tracker, recommendations, ...) is one
``Area`` in ``areas.AREAS``: a short summary for the snapshot every turn starts
with, and a bounded detail read for the ``read_dashboard`` tool. Areas call the
same services the dashboard pages call, so the agent and the screen agree.
"""
