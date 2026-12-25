from __future__ import annotations

import json
import time


def append_entry(path: str | None, entry: dict[str, object]) -> None:
    """Append one timestamped entry to the JSONL log. No path, no log."""
    if path is None:
        return
    stamped = {**entry, "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    with open(path, "a") as f:
        f.write(json.dumps(stamped, ensure_ascii=False) + "\n")
