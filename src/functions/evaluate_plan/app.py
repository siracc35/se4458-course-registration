"""Timetable and credit limit depend on the other courses, so this runs sequentially."""
from common import repository, rules
from common.errors import PermanentServiceError
from common.lambda_utils import lambda_handler, logger


@lambda_handler
def handler(event, context):
    request = event["context"]
    student_id, semester = request["studentId"], request["semester"]

    student = repository.get_student(student_id)
    if student is None:
        raise PermanentServiceError(f"Student {student_id} disappeared during processing")
    load = repository.get_load(student_id, semester)
    enrolments = repository.list_enrolments(student_id, semester)

    plan = rules.build_plan(
        request["courseChecks"], enrolments,
        rules.registered_credits(load, enrolments), student.get("maxCredits", 0))

    logger.info("%s: %d planned, %d rejected", request["registrationId"],
                len(plan["planned"]), len(plan["rejected"]))
    return plan
