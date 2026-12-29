"""Re-read stored AI answers that name the brand and correct their sentiment label.

Answers saved before the model-based check were labelled by a keyword list that called
nearly everything neutral, so the Sentiment card sat at 50. This re-labels them.

    python manage.py rescore_sentiment                  # dry run: counts, no model calls
    python manage.py rescore_sentiment --apply          # re-read and write the new labels
    python manage.py rescore_sentiment --apply --limit 200 --run-id 42

One cheap-model call per answer, so --limit lets a first pass be small. An answer the
model call fails on keeps its stored label.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand

from apps.analyzer.models import PromptResult
from apps.analyzer.pipeline.ai_visibility import _build_brand_aliases
from apps.analyzer.pipeline.answer_sentiment import classify


class Command(BaseCommand):
    help = "Re-read stored answers that name the brand with the model-based sentiment check."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Call the model and write the labels.")
        parser.add_argument("--limit", type=int, default=None, help="Re-read at most this many answers.")
        parser.add_argument("--run-id", type=int, default=None, help="Only answers of this analysis run.")

    def handle(self, *args, **options):
        answers = self._answers(options["run_id"], options["limit"])
        total = len(answers)
        if not options["apply"]:
            self.stdout.write(
                f"DRY RUN: {total} answer(s) that name the brand would be re-read "
                f"(one model call each). Add --apply to run it."
            )
            return
        changed = kept = 0
        for result in answers:
            if self._rescore(result):
                changed += 1
            else:
                kept += 1
        self.stdout.write(f"Done: read {total}, changed {changed}, kept {kept}.")

    def _answers(self, run_id: int | None, limit: int | None) -> list[PromptResult]:
        qs = (
            PromptResult.objects.filter(brand_mentioned=True)
            .exclude(response_text="")
            .select_related("prompt_track__analysis_run")
            .order_by("id")
        )
        if run_id is not None:
            qs = qs.filter(prompt_track__analysis_run_id=run_id)
        return list(qs[:limit] if limit else qs)

    def _rescore(self, result: PromptResult) -> bool:
        """Write the model's label when it differs. False when kept (same, or no verdict)."""
        run = result.prompt_track.analysis_run
        aliases = _build_brand_aliases(run.brand_name, run.url)
        label = classify(result.response_text, run.brand_name, aliases)
        if label is None or label == result.sentiment:
            return False
        result.sentiment = label
        result.save(update_fields=["sentiment"])
        return True
