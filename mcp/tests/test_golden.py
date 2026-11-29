import pytest

from pb_mcp.golden import load_cases, run_case

CASES = load_cases()


def test_golden_has_enough_cases():
    assert len(CASES) >= 15


@pytest.mark.live
@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
async def test_golden(svc, case):
    if case.get("llm"):
        pytest.importorskip("yaml")
    ok, msg = await run_case(svc, case)
    assert ok, f"{case['id']} «{case['question']}»: {msg}"
