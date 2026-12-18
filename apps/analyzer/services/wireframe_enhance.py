"""Enhance a pre-launch Excel wireframe with the same writer and rules as a live page.

Each row is one section. The writer proposes rewrites, then the same guardrails as the
page scan keep only edits that add something, stay about as long, invent no numbers and
leave prices, buttons and customer quotes alone. Anything the fact check cannot support
is listed on its own sheet.
"""

from __future__ import annotations

from ..models import AnalysisRun
from . import page_section_audit, wireframe_sheet

TITLE = "Wireframe"


def enhance_wireframe(run: AnalysisRun, data: bytes) -> bytes:
    """The uploaded workbook, rewritten in place. Raises WireframeError or PageEnhancerError."""
    wf = wireframe_sheet.read_wireframe(data)
    context = page_section_audit.page_context(run, run.organization.url or run.url, TITLE)
    results = page_section_audit.plan_results(run, context, wf.sections)
    passed, issues = page_section_audit.check_results(results, context, wf.sections)
    return wireframe_sheet.write_wireframe(wf, results, [] if passed else issues)
