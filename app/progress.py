"""In-memory progress of drawings being read (one server process), for the progress bar."""
from __future__ import annotations

import threading
import time

_lock = threading.Lock()
_state: dict[int, dict] = {}


def update(drawing_id: int, **kw) -> None:
    with _lock:
        cur = _state.setdefault(drawing_id, {"started": time.time()})
        if cur.get("phase") == "queued" and kw.get("phase") not in (None, "queued"):
            cur["started"] = time.time()          # time is counted from when reading actually starts
        cur.update(kw)
        cur["updated"] = time.time()


def finish(drawing_id: int) -> None:
    with _lock:
        _state.pop(drawing_id, None)


def get(drawing_ids) -> dict:
    now = time.time()
    with _lock:
        out = {}
        for did in drawing_ids:
            st = _state.get(did)
            if not st:
                continue
            d = dict(st)
            d["elapsed_s"] = round(now - d["started"], 1)
            done, total = d.get("done", 0), d.get("total", 0)
            # weight: preparing pages is the first 5%, reading/measuring (weighted by page type) the rest
            if d.get("phase") == "prepare":
                d["percent"] = round(5 * (done / total) if total else 0, 1)
            elif d.get("phase") == "read":
                frac = (d["done_w"] / d["total_w"]) if d.get("total_w") else (done / total if total else 0)
                d["percent"] = round(5 + 95 * frac, 1)
            elif d.get("phase") == "queued":
                d["percent"] = 0.0
            else:
                d["percent"] = 99.0
            if d["percent"] > 3 and d.get("phase") != "queued":
                d["eta_s"] = round(d["elapsed_s"] * (100 - d["percent"]) / d["percent"])
            out[did] = d
        return out


_cancel: set[int] = set()


def cancel(drawing_id: int) -> None:
    with _lock:
        _cancel.add(drawing_id)
        if drawing_id in _state:
            _state[drawing_id].update(action="Stopping…", phase=_state[drawing_id].get("phase"))


def is_cancelled(drawing_id: int) -> bool:
    with _lock:
        return drawing_id in _cancel


def clear_cancel(drawing_id: int) -> None:
    with _lock:
        _cancel.discard(drawing_id)
