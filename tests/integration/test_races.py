"""Forced races: both requests pass every read-only check before either one writes.

The X1/X2 scenarios start two executions together but cannot control their
timing. Here a barrier holds both executions right before EnrollCourse, so only
the DynamoDB transaction can keep the last seat and the credit limit safe.
"""
import threading

import pytest

import run_scenarios
from scenarios import SCENARIOS


@pytest.mark.parametrize("test_id", ["X1", "X2"])
def test_transaction_decides_a_forced_race(stack, test_id):
    (scenario,) = [s for s in SCENARIOS if s.test_id == test_id]
    barrier = threading.Barrier(2, timeout=30)
    enrol = stack.lambdas.handler("enroll_course")

    def enrol_together(event, context):
        barrier.wait()
        return enrol(event, context)

    stack.lambdas.handlers["enroll_course"] = enrol_together
    try:
        result = run_scenarios.run_scenario(stack, scenario)
    finally:
        stack.lambdas.handlers["enroll_course"] = enrol

    assert result["checks"].passed, [row for row in result["checks"].rows if not row[3]]
    for run in result["runs"]:  # both really reached the enrolment step
        assert "EnrollCourse" in run["history"].entered
