"""Task-queue adapters.

``dispatch`` sends work by task NAME so an app never imports a worker module.
"""

from .dispatch import (  # noqa: F401
    ANALYSIS_RUN,
    ANALYSIS_SCHEDULED,
    COMPETITOR_AUDIT,
    GEO_PILLARS,
    OUTREACH_BENCHMARK,
    PROMPT_VOLUME,
    SITEMAP_AUDIT,
    is_eager,
    send,
)
