"""Golden-set evaluation (tests/golden.yaml) against the Service; used by pytest and scripts/run_golden.py."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import yaml

from .service import Service, ToolFailure

GOLDEN = Path(__file__).resolve().parents[1] / "tests" / "golden.yaml"


def load_cases() -> list[dict]:
    return yaml.safe_load(GOLDEN.read_text(encoding="utf-8"))


def _get(obj: Any, path: str) -> Any:
    cur = obj
    for part in path.split("."):
        if isinstance(cur, list):
            cur = cur[int(part)] if int(part) < len(cur) else None
        elif isinstance(cur, dict):
            cur = cur.get(part)
        else:
            return None
    return cur


async def call(svc: Service, tool: str, args: dict):
    fn = getattr(svc, tool)
    return await fn(**args)


async def run_case(svc: Service, case: dict) -> tuple[bool, str]:
    try:
        res = await call(svc, case["tool"], case.get("args", {}))
    except ToolFailure as e:
        if case.get("error"):
            return e.code == case["error"], f"error {e.code}"
        return False, f"unexpected error: {e.render()[:200]}"
    if case.get("error"):
        return False, "expected error, got result"
    data = res.model_dump()
    text = json.dumps(data, ensure_ascii=False)
    msgs = []
    ok = True
    if "top_k" in case:
        tk = case["top_k"]
        items = data.get("results") or data.get("events") or []
        top = [i.get("id") for i in items[: tk.get("k", 3)]]
        want = tk["ids"]
        hit = all(w in top for w in want) if tk.get("all") else any(w in top for w in want)
        ok &= hit
        msgs.append(f"top{tk.get('k', 3)}={top}")
    for s in case.get("contains", []) or []:
        if s not in text:
            ok = False
            msgs.append(f"missing {s}")
    for path, want in (case.get("equals") or {}).items():
        got = _get(data, path)
        good = (str(got).startswith(str(want)) if isinstance(want, str) and got is not None else got == want)
        if not good:
            ok = False
            msgs.append(f"{path}={got!r} != {want!r}")
    return ok, "; ".join(msgs) or "ok"
