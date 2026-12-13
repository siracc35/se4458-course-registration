"""Does the student exist, may they register, and is the semester open?"""
from common import config, repository, rules
from common.faults import inject_fault
from common.lambda_utils import lambda_handler, logger


@lambda_handler
def handler(event, context):
    request = event["context"]
    inject_fault("CheckEligibility", request.get("simulate"), event.get("retryCount", 0))

    student = repository.get_student(request["studentId"])
    reasons = rules.eligibility_reasons(
        student, request["semester"], config.active_semester())

    logger.info("%s eligibility reasons: %s", request["registrationId"], reasons)
    return {"passed": not reasons, "reasons": reasons}
