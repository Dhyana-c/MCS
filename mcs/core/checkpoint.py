"""Atomic local checkpoints for long-running graph work."""

import json
import threading
import time


def replace_checkpoint(tmp, target):
    # Windows denies replacement while a reader briefly holds the destination.
    for attempt in range(12):
        try:
            tmp.replace(target)
            return
        except PermissionError:
            if attempt == 11:
                raise
            time.sleep(min(0.01 * 2**attempt, 1))


def write(path, value):
    tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), encoding="utf8")
    replace_checkpoint(tmp, path)


def read(path):
    return json.loads(path.read_text(encoding="utf8"))
