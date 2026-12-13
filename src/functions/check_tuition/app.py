"""Does the student owe tuition?"""
from common import repository, rules
from common.faults import inject_fault
from common.lambda_utils import lambda_handler, logger


@lambda_handler
def handler(event, context):
    request = event["context"]
    inject_fault("CheckTuition", request.get("simulate"), event.get("retryCount", 0))

    reasons = rules.tuition_reasons(repository.get_student(request["studentId"]))

    logger.info("%s tuition reasons: %s", request["registrationId"], reasons)
    return {"passed": not reasons, "reasons": reasons}
