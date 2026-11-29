#!/usr/bin/env python3
"""Run tests/golden.yaml and print a pass/fail table:  python scripts/run_golden.py [--no-llm]"""
import argparse
import asyncio
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from pb_mcp.config import get_settings  # noqa: E402
from pb_mcp.golden import load_cases, run_case  # noqa: E402
from pb_mcp.service import Service  # noqa: E402


async def main(no_llm: bool) -> int:
    svc = Service(get_settings())
    passed = total = 0
    try:
        for c in load_cases():
            if no_llm and c.get("llm"):
                continue
            total += 1
            ok, msg = await run_case(svc, c)
            passed += ok
            print(f"{'PASS' if ok else 'FAIL'} {c['id']} [{c['tool']}] {c['question']} — {msg}")
    finally:
        await svc.aclose()
    print(f"\nGOLDEN: {passed}/{total} passed")
    return 0 if passed == total else 1


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-llm", action="store_true")
    raise SystemExit(asyncio.run(main(ap.parse_args().no_llm)))
