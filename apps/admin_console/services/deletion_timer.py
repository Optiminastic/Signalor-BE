"""Where the time goes in a big delete: seconds per database table, for one log line."""

from __future__ import annotations

import re
import time
from collections import Counter

_TABLE = re.compile(r'(?:FROM|UPDATE|INTO) "(\w+)"', re.IGNORECASE)


class StatementTimer:
    """Use with ``connection.execute_wrapper``. Keeps table names and times, never values."""

    def __init__(self) -> None:
        self.seconds: Counter[str] = Counter()
        self.statements = 0

    def __call__(self, execute, sql, params, many, context):
        started = time.monotonic()
        try:
            return execute(sql, params, many, context)
        finally:
            table = _TABLE.search(str(sql))
            self.seconds[table.group(1) if table else "other"] += time.monotonic() - started
            self.statements += 1

    def summary(self, top: int = 5) -> str:
        slowest = ", ".join(f"{name} {spent:.1f}s" for name, spent in self.seconds.most_common(top))
        return f"{self.statements} statements, slowest: {slowest}"
