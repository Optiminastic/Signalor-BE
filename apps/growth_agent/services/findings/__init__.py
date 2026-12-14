"""
Findings: things the agent notices about the brand's site that the owner has to
fix, turned into to-dos on the Calendar.

- ``detect``: pure detectors (site state, sitemap, indexing, setup) -> ``Finding``.
- ``sync``: one open to-do per finding kind; updated as the finding changes,
  closed by itself when the problem is gone, never re-opened while dismissed.
- ``collect``: gathers each source's inputs and runs detect + sync.
"""
