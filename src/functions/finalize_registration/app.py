"""Persist the result of every course and the final registration status."""
from common import items, repository, rules
from common.aws import table
from common.errors import PermanentServiceError
from common.faults import inject_fault
from common.lambda_utils import lambda_handler, logger, now_iso


def request_reasons(request):
    """Reasons that reject the whole request."""
    reasons = list(request.get("rejectionReasons", []))
    for check in request.get("checks", []):
        reasons.extend(check["reasons"])
    return rules.unique_reasons(reasons)


def course_results(request, reasons):
    if reasons:
        return [{**course, "status": rules.REJECTED, "reasonCode": reasons[0]["code"],
                 "reason": reasons[0]["message"]} for course in request["courses"]]
    rejected = [{**course, "status": rules.REJECTED}
                for course in request.get("plan", {}).get("rejected", [])]
    return sorted(request.get("enrollments", []) + rejected, key=lambda item: item["order"])


@lambda_handler
def handler(event, context):
    request = event["context"]
    inject_fault("FinalizeRegistration", request.get("simulate"), event.get("retryCount", 0))

    registration_id = request["registrationId"]
    record = repository.get_registration(registration_id)
    if record is None or record.get("executionArn") != request["executionArn"]:
        raise PermanentServiceError(f"{registration_id} is not owned by this execution")

    reasons = request_reasons(request)
    results = course_results(request, reasons)
    status = rules.REJECTED if reasons else rules.overall_status(results)

    items.replace_items(registration_id, request["executionArn"], results)
    rejected_codes = [] if reasons else [
        result["reasonCode"] for result in results if result["status"] == rules.REJECTED]
    table("REGISTRATIONS_TABLE").update_item(
        Key={"registrationId": registration_id},
        UpdateExpression=("SET #status = :status, processedAt = :now, "
                          "rejectionReasons = :reasons, rejectedCourseCodes = :codes"),
        ConditionExpression="executionArn = :arn",
        ExpressionAttributeNames={"#status": "status"},
        ExpressionAttributeValues={
            ":status": status, ":now": now_iso(), ":reasons": reasons,
            ":codes": rejected_codes, ":arn": request["executionArn"],
        },
    )

    logger.info("%s finished as %s", registration_id, status)
    fields = ("courseId", "sectionId", "status", "reasonCode", "reason")
    return {
        "registrationId": registration_id,
        "studentId": request["studentId"],
        "semester": request["semester"],
        "status": status,
        "items": [{name: result[name] for name in fields} for result in results],
        "rejectionReasons": reasons,
    }
