"""The brief note /restart leaves behind, so the bot can confirm it is back.

The handler records where its "restarting…" message is, replaces the process
with os.execv, and the fresh process finds the note on startup, edits that
message to say the bot is back, and deletes the note. A plain file is used
(on purpose): execv keeps the same container, so no database change is
needed, and a lost file (container rebuilt in between) just means no edit.
"""

import json
import logging
from typing import Optional

import config

log = logging.getLogger("restart")
_PATH = config.DATA_DIR / "restart.json"


def save(chat_id: int, message_id: int) -> None:
    try:
        _PATH.parent.mkdir(parents=True, exist_ok=True)
        _PATH.write_text(json.dumps({"chat": chat_id, "message_id": message_id}), encoding="utf-8")
    except OSError as exc:
        log.debug("could not leave the restart note: %s", exc)


def take() -> Optional[dict]:
    """Read the note and delete it; None when there is nothing to confirm."""
    try:
        data = json.loads(_PATH.read_text(encoding="utf-8"))
        _PATH.unlink(missing_ok=True)
        return data if isinstance(data, dict) and data.get("chat") and data.get("message_id") else None
    except (OSError, ValueError):
        return None
