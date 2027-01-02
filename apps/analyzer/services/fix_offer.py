"""What signalor.ai itself does about each fix, in one line, for the fix list and its Excel file.

Only what the app really does: the agent's own catalogue decides which fixes it offers, and
nothing goes live without the customer's approval.
"""

from __future__ import annotations

from core.ports import code_fix

from ..site_audit.mapping import FINDING_PREFIX

AGENT = "Once your site is connected, the agent prepares this fix. You only approve it."
PAGE_TEXT = "The agent drafts better text for this page. You only approve it."
ARTICLE = "The agent drafts the content that answers this. You only approve it."
PITCH = "Ask for a place on this kind of site, from Backlinks on desktop."
RECHECK = "We check this again in every analysis, so you see when it is solved."
SITE_FOR_SALE = "Get placed here through signalor.ai"
SITE_ON_REQUEST = "Request a place here through signalor.ai"

# Writing problems: the Page Enhancer rewrites the page, no change to the site's code.
_WRITING = {
    "thin_content",
    "subheadings_missing",
    "key_info_first",
    "too_promotional",
    "keyword_overuse",
    "add_facts_numbers",
}


def for_fix(finding_code: str, *, off_page: bool, content: bool) -> str:
    """The line for one fix."""
    if off_page:
        return PITCH
    from_audit = finding_code.startswith(FINDING_PREFIX)
    if finding_code.removeprefix(FINDING_PREFIX) in _WRITING:
        return PAGE_TEXT
    if content and not from_audit:
        return ARTICLE
    return AGENT if code_fix.is_agent_fixable(finding_code) else RECHECK


def for_site(*, for_sale: bool) -> str:
    """The line for one site AI used: we sell a place on it, or the customer can request one."""
    return SITE_FOR_SALE if for_sale else SITE_ON_REQUEST
