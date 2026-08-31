import asyncio

from evals.runner import run_suite


def test_deterministic_workflow_evaluation_suite_passes():
    results = asyncio.run(run_suite())
    assert len(results) == 3
    assert all(result.passed for result in results)
    assert any(result.status == "degraded" for result in results)
