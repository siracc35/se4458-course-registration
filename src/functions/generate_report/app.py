"""Scheduled report, part 3: combine both parts and store the report in S3."""
import json

from botocore.exceptions import ClientError

import render
from common import config
from common.aws import s3
from common.lambda_utils import lambda_handler, logger, now_iso

COMPARED = ("totalProcessed", "approved", "partiallyApproved", "rejected", "failed",
            "duplicateAttempts")


def previous_report(bucket, key):
    try:
        return json.loads(s3().get_object(Bucket=bucket, Key=key)["Body"].read())
    except ClientError as error:
        if error.response["Error"]["Code"] == "NoSuchKey":
            return None
        raise


def changes_since(previous, registrations):
    if previous is None:
        return None
    before = previous["registrations"]
    return {"previousGeneratedAt": previous["generatedAt"],
            **{name: registrations[name] - before.get(name, 0) for name in COMPARED}}


def put(bucket, key, body, content_type):
    s3().put_object(Bucket=bucket, Key=key, Body=body.encode("utf-8"),
                    ContentType=f"{content_type}; charset=utf-8")


@lambda_handler
def handler(event, context):
    semester, registrations = event["semester"], event["registrations"]
    bucket = config.reports_bucket()
    prefix = f"reports/{semester}"
    generated_at = now_iso()

    report = {
        "semester": semester,
        "generatedAt": generated_at,
        "reportingPeriod": f"All requests for {semester} up to the generation time",
        "registrations": registrations,
        "occupancy": event["occupancy"],
        "sincePreviousReport": changes_since(
            previous_report(bucket, f"{prefix}/latest.json"), registrations),
    }
    base = f"{prefix}/{generated_at.replace(':', '-')}"
    body = json.dumps(report, indent=2)
    put(bucket, f"{base}.json", body, "application/json")
    put(bucket, f"{base}.html", render.to_html(report), "text/html")
    put(bucket, f"{base}.csv", render.to_csv(report), "text/csv")
    put(bucket, f"{prefix}/latest.json", body, "application/json")  # written last

    logger.info("Report written to s3://%s/%s.json", bucket, base)
    return {"semester": semester, "generatedAt": generated_at, "bucket": bucket,
            "keys": [f"{base}.json", f"{base}.html", f"{base}.csv", f"{prefix}/latest.json"]}
