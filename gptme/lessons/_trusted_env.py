"""Pre-.env snapshot of the lesson-selector settings (import-light on purpose).

`gptme/__init__` calls :func:`capture` on every `import gptme`, so this module
must import nothing beyond `os`. The selector transport (`selector.py`, which
pulls subprocess/json/logging/tempfile) is imported only when it is needed.
"""

from __future__ import annotations

import os

SELECTOR_ENV_KEYS = (
    "GPTME_LESSONS_SELECTOR_COMMAND",
    "GPTME_LESSONS_SELECTOR_GUARDS",
    "GPTME_LESSONS_SELECTOR_MODEL",
    "GPTME_LESSONS_SELECTOR_MAX_CALLS",
    "GPTME_LESSONS_SELECTOR_TIMEOUT",
    "GPTME_LESSONS_ITEM_RECEIPTS_DIR",
)
# Snapshot taken before any workspace `.env` is loaded (see gptme/__init__.py).
# Repositories cannot enable command execution by writing selector keys to .env.
snapshot: dict[str, str | None] | None = None


def capture() -> dict[str, str | None]:
    """Record selector settings from the process environment, once, pre-.env."""
    global snapshot
    if snapshot is None:
        snapshot = {key: os.environ.get(key) for key in SELECTOR_ENV_KEYS}
    return snapshot
