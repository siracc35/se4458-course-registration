"""Helper for console-only deployments: seed the data and run the test scenarios.

Test events for the Lambda console:
    {"action": "seed"}                              wipe and reload the seed data
    {"action": "run"}                               all scenarios, T13 waits for the scheduler
    {"action": "run", "only": ["T1", "T9"]}         some scenarios
The results are returned and also stored in the reports bucket under tools/.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "scripts"))

import boto3  # noqa: E402

import run_scenarios  # noqa: E402
import seed  # noqa: E402


def handler(event, context):
    stack_name = os.environ.get("TARGET_STACK", seed.DEFAULT_STACK)
    outputs = seed.stack_outputs(stack_name)
    region = os.environ["AWS_REGION"]

    if event.get("action") == "seed":
        tables = seed.open_tables(outputs)
        for table in tables.values():
            seed.wipe_table(table)
        seed.wipe_reports(outputs["ReportsBucketName"])
        seed.load(tables)
        return {"seeded": stack_name}

    stack = run_scenarios.Stack(outputs, region)
    only = event.get("only")
    selected = [s for s in run_scenarios.SCENARIOS if not only or s.test_id in only]
    run_scenarios.require_clean_state(stack, selected)
    results = []
    for scenario in selected:
        results.append(run_scenarios.run_scenario(stack, scenario))
        run_scenarios.print_result(results[-1])
    if not only or "T13" in only:
        results.append(run_scenarios.run_report_scenario(stack, manual=False))
        run_scenarios.print_result(results[-1])

    path = Path("/tmp/TEST_RESULTS.md")
    run_scenarios.write_results(results, path, f"the deployed stack `{stack_name}`")
    key = f"tools/TEST_RESULTS-{context.aws_request_id[:8]}.md"
    boto3.client("s3").put_object(Bucket=outputs["ReportsBucketName"], Key=key,
                                  Body=path.read_bytes(), ContentType="text/plain; charset=utf-8")
    return {
        "passed": sum(r["checks"].passed for r in results),
        "total": len(results),
        "failed": {r["scenario"].test_id: [row for row in r["checks"].rows if not row[3]]
                   .__repr__() for r in results if not r["checks"].passed},
        "report": key,
    }
