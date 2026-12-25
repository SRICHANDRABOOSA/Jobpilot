"""Read-only source adapters. Live mode and a configured source are both required."""

import subprocess

from .alerts import authorize_gmail, gmail_jobs, notification_jobs
from .feeds import FeedStopped, board_jobs

__all__ = ["authorize_gmail", "collect"]


def collect(config, kind, get_secret, set_secret):
    """Yield independent records. Never include response text, tokens or URLs in errors."""
    if config.get("mode") != "live":
        return
    if kind == "feeds":
        for board in config.get("companies", []):
            name = "Board"
            try:
                name = str(board["company"])[:70]
                yield from board_jobs(board)
            except FeedStopped as exc:
                yield {"source": name, "error": str(exc)}
            except (
                OSError,
                KeyError,
                ValueError,
                AttributeError,
                TypeError,
                SyntaxError,
                RecursionError,
            ) as exc:
                yield {
                    "source": name,
                    "error": f"Feed unavailable. Check settings ({type(exc).__name__}).",
                }
    elif kind == "mail" and config.get("gmail", {}).get("enabled") is True:
        try:
            yield from gmail_jobs(get_secret, set_secret)
        except Exception as exc:  # noqa: BLE001 - optional providers can include credentials in messages.
            yield {"source": "Gmail", "error": f"Check read-only authorization ({type(exc).__name__})."}
    elif kind == "notifications" and config.get("notifications", {}).get("enabled") is True:
        try:
            yield from notification_jobs()
        except (OSError, subprocess.SubprocessError):
            yield {"source": "Mac notifications", "error": "Check Accessibility and banner support."}
