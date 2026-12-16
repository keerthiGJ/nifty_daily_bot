"""Event-day calendar loader. Blocks fresh entries on high-risk event days."""
from __future__ import annotations

import json
import logging
from pathlib import Path

log = logging.getLogger("nifty_bot.events")


def load_event_calendar(path: Path) -> dict[str, str]:
    """Load {"YYYY-MM-DD": "reason"} JSON. Missing or bad file returns {}."""
    if path is None or not Path(path).is_file():
        return {}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception as exc:
        log.warning("Event calendar %s could not be read: %s", path, exc)
        return {}
    if not isinstance(raw, dict):
        log.warning("Event calendar %s must be a JSON object of date -> reason.", path)
        return {}
    out: dict[str, str] = {}
    for key, val in raw.items():
        date_str = str(key).strip()[:10]
        if date_str:
            out[date_str] = str(val or "Event")
    return out


def event_for_date(path: Path, date_str: str) -> str:
    """Return the event name for YYYY-MM-DD, or empty string when it is a normal day."""
    return load_event_calendar(path).get(str(date_str)[:10], "")
