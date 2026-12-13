"""End-to-end tests: the real ASL files and handlers, T1..T13, on a local stack.

    pip install -r tests/integration/requirements.txt
    python -m pytest tests/integration

Set RESULTS_FILE to also write the Markdown result document.
"""
import json
import os
import re
from pathlib import Path

import pytest

import run_scenarios
from local_aws import object_created_event, matches
from scenarios import SCENARIOS

RESULTS = []


def failures(result):
    return [f"{what}: expected {expected!r}, got {actual!r}"
            for what, expected, actual, ok in result["checks"].rows if not ok]


@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.test_id for s in SCENARIOS])
def test_scenario(stack, scenario):
    result = run_scenarios.run_scenario(stack, scenario)
    RESULTS.append(result)
    assert not failures(result)


def test_t13_scheduled_report(stack):
    result = run_scenarios.run_report_scenario(stack)
    RESULTS.append(result)
    assert not failures(result)
    if os.environ.get("RESULTS_FILE"):
        run_scenarios.write_results(RESULTS, Path(os.environ["RESULTS_FILE"]),
                                    "a local emulation (moto)")


def test_retries_back_off(stack):
    """The retried tasks of T9 waited between attempts instead of hammering."""
    assert stack.retry_waits
    assert all(0 <= seconds <= 16 for seconds in stack.retry_waits)


def test_notifications_published(stack):
    sqs = run_scenarios.boto3.client("sqs")
    subjects = []
    while True:
        page = sqs.receive_message(QueueUrl=stack.notification_queue, MaxNumberOfMessages=10)
        if not page.get("Messages"):
            break
        for message in page["Messages"]:
            subjects.append(json.loads(message["Body"])["Subject"])
            sqs.delete_message(QueueUrl=stack.notification_queue,
                               ReceiptHandle=message["ReceiptHandle"])
    assert any("REG-T01: APPROVED" in s for s in subjects)
    assert sum("REG-T11:" in s for s in subjects) == 1, "a duplicate must not notify again"
    assert not any("REG-X03" in s for s in subjects)


@pytest.mark.parametrize("key, started", [
    ("incoming/a.json", True),
    ("incoming/2026/a.json", True),
    ("incoming/a.txt", False),
    ("reports/2026-FALL/latest.json", False),
    ("a.json", False),
])
def test_event_rule_filter(stack, key, started):
    bucket = stack.outputs["IncomingBucketName"]
    assert matches(stack.rule_pattern, object_created_event(bucket, key, 1)) is started


def test_event_rule_ignores_reports_bucket(stack):
    event = object_created_event(stack.outputs["ReportsBucketName"], "incoming/a.json", 1)
    assert not matches(stack.rule_pattern, event)


def test_functions_stay_within_their_iam_policies(stack):
    """moto does not enforce IAM, so compare the calls made with template.yaml."""
    functions = stack.template.of_type("AWS::Serverless::Function")
    logical_names = {props["CodeUri"].rstrip("/").split("/")[-1]: name
                     for name, props in functions.items()}

    def pattern(resource):
        """A policy resource as a regex over the physical names the harness uses."""
        if "GetAtt" in resource:
            return re.escape(stack.names[resource["GetAtt"].split(".")[0]])
        if "Ref" in resource:
            return re.escape(stack.names[resource["Ref"]])
        text = re.sub(r"\$\{(\w+)(\.Arn)?\}", lambda m: stack.names[m[1]], resource["Sub"])
        return re.escape(text).replace(r"\*", ".*")

    missing = []
    for folder, action, resource in sorted(stack.recorder.calls):
        statements = [s for policy in functions[logical_names[folder]]["Policies"]
                      for s in policy["Statement"]]
        allowed = any(
            action in ([s["Action"]] if isinstance(s["Action"], str) else s["Action"])
            and any(re.fullmatch(pattern(r), resource) for r in
                    (s["Resource"] if isinstance(s["Resource"], list) else [s["Resource"]]))
            for s in statements)
        if not allowed:
            missing.append(f"{folder}: {action} on {resource}")
    assert stack.recorder.calls and not missing
