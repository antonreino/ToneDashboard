"""Retry timing helpers for Telegram's long-polling API."""
from __future__ import annotations

from typing import Any


def retry_after_seconds(error: BaseException, fallback: int) -> int:
    """Use Telegram's 429 retry_after value and cap network retry waits."""
    fallback = min(300, max(5, int(fallback)))
    response: Any = getattr(error, "response", None)
    if response is None or getattr(response, "status_code", None) != 429:
        return fallback
    try:
        retry_after = int(response.json().get("parameters", {}).get("retry_after", fallback))
    except (ValueError, TypeError, AttributeError):
        return fallback
    return min(3600, max(5, retry_after))
