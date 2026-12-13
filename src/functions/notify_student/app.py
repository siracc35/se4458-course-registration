"""Simulated student notification through SNS."""
from common import config, repository
from common.aws import sns, table
from common.faults import inject_fault
from common.lambda_utils import lambda_handler, logger


def message_for(result):
    lines = [
        f"Registration {result['registrationId']} for {result['semester']}: "
        f"{result['status']}",
        f"Student: {result['studentId'] or 'unknown'}",
    ]
    for item in result["items"]:
        detail = f" - {item['reason']}" if item["reason"] else ""
        lines.append(f"  {item['courseId']} section {item['sectionId']}: "
                     f"{item['status']}{detail}")
    lines.extend(f"  {entry['message']}" for entry in result["rejectionReasons"])
    return "\n".join(lines)


@lambda_handler
def handler(event, context):
    request = event["context"]
    inject_fault("NotifyStudent", request.get("simulate"), event.get("retryCount", 0))

    result = request["result"]
    registration_id = result["registrationId"]
    record = repository.get_registration(registration_id) or {}
    if record.get("notificationStatus") != "SENT":  # do not send twice on a retry
        message = message_for(result)
        sns().publish(
            TopicArn=config.notification_topic_arn(),
            Subject=f"Course registration {registration_id}: {result['status']}"[:100],
            Message=message,
        )
        table("REGISTRATIONS_TABLE").update_item(
            Key={"registrationId": registration_id},
            UpdateExpression="SET notificationStatus = :sent",
            ConditionExpression="attribute_exists(registrationId)",
            ExpressionAttributeValues={":sent": "SENT"},
        )
        logger.info("Notification sent:\n%s", message)

    return {"registrationId": registration_id, "notificationStatus": "SENT"}
