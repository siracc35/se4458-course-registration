"""RegistrationItems writes, shared by finalize_registration and handle_failure."""
from common import repository
from common.aws import table


def replace_items(registration_id, execution_arn, results):
    """Store one row per requested course, replacing the rows of earlier attempts."""
    items = {}
    for result in results:
        key = repository.section_key(result["courseId"], result["sectionId"])
        if key in items:  # the same section listed twice in one request
            key = f"{key}#{result['order'] + 1}"
        items[key] = {
            "registrationId": registration_id, "sectionKey": key,
            "courseId": result["courseId"], "sectionId": result["sectionId"],
            "status": result["status"], "reasonCode": result["reasonCode"],
            "reason": result["reason"], "executionArn": execution_arn,
        }
    stale = [item["sectionKey"] for item in repository.list_items(registration_id)
             if item["sectionKey"] not in items]
    with table("ITEMS_TABLE").batch_writer() as batch:
        for key in stale:
            batch.delete_item(Key={"registrationId": registration_id, "sectionKey": key})
        for item in items.values():
            batch.put_item(Item=item)
