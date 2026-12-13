"""Scheduled report, part 1: what happened to the registration requests."""
from collections import Counter

from boto3.dynamodb.conditions import Key

from common import config, repository, rules
from common.lambda_utils import lambda_handler, logger

TOP_REASONS = 5


def summarise(registrations):
    statuses = Counter(r.get("status") for r in registrations)
    reasons = Counter()
    for registration in registrations:
        reasons.update(entry["code"] for entry in registration.get("rejectionReasons", []))
        reasons.update(registration.get("rejectedCourseCodes", []))
    ranked = sorted(reasons.items(), key=lambda pair: (-pair[1], pair[0]))
    return {
        "totalProcessed": sum(statuses.values()) - statuses[rules.PROCESSING],
        "approved": statuses[rules.APPROVED],
        "partiallyApproved": statuses[rules.PARTIALLY_APPROVED],
        "rejected": statuses[rules.REJECTED],
        "failed": statuses[rules.FAILED],
        "inProgress": statuses[rules.PROCESSING],
        "duplicateAttempts": sum(r.get("duplicateAttempts", 0) for r in registrations),
        "notificationFailures": sum(
            1 for r in registrations if r.get("notificationStatus") == "FAILED"),
        "topRejectionReasons": [
            {"code": code, "count": count} for code, count in ranked[:TOP_REASONS]],
    }


@lambda_handler
def handler(event, context):
    semester = event.get("semester") or config.active_semester()
    registrations = repository.query_all(
        "REGISTRATIONS_TABLE", IndexName="semester-index",
        KeyConditionExpression=Key("semester").eq(semester))
    summary = {"semester": semester, **summarise(registrations)}
    logger.info("Registration summary: %s", summary)
    return summary
