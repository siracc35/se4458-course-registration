"""Static checks of the state machine definitions."""
import json

import pytest

from conftest import ROOT


def tasks(node):
    """Every Lambda task, including those inside Parallel and Map states."""
    if isinstance(node, dict):
        if node.get("Type") == "Task" and node["Resource"].startswith("${"):
            yield node
        for value in node.values():
            yield from tasks(value)
    elif isinstance(node, list):
        for value in node:
            yield from tasks(value)


@pytest.mark.parametrize("name", ["registration", "reporting"])
def test_every_lambda_task_survives_throttling(name):
    """The account may run only 5 Lambdas at once, so throttling needs a long budget."""
    path = ROOT / "statemachines" / f"{name}.asl.json"
    found = list(tasks(json.loads(path.read_text(encoding="utf-8"))))

    assert found
    for task in found:
        throttling, general = task["Retry"]
        assert throttling["ErrorEquals"] == ["Lambda.TooManyRequestsException"]
        assert throttling["MaxAttempts"] >= 8
        assert {"TransientServiceError", "Sandbox.Timedout"} <= set(general["ErrorEquals"])
