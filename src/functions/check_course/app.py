"""Read-only checks for one requested course (runs once per course in a Map)."""
from common import repository, rules
from common.faults import inject_fault
from common.lambda_utils import lambda_handler, logger


@lambda_handler
def handler(event, context):
    inject_fault("CheckCourse", event.get("simulate"), event.get("retryCount", 0))

    student_id, semester = event["studentId"], event["semester"]
    course_id, section_id = event["course"]["courseId"], event["course"]["sectionId"]

    section = repository.get_section(semester, course_id, section_id)
    course = repository.get_course(course_id)
    history, enrolment = {}, None
    if section and course:
        for needed in [course_id, *course.get("prerequisites", [])]:
            history[needed] = repository.get_history(student_id, needed)
        enrolment = repository.get_enrolment(student_id, semester, course_id)

    problem = rules.course_rejection(section, course, history, enrolment)
    logger.info("%s %s#%s: %s", event["registrationId"], course_id, section_id,
                problem["code"] if problem else "eligible")
    return {
        "courseId": course_id,
        "sectionId": section_id,
        "order": event["course"]["order"],
        "eligible": problem is None,
        "reasonCode": problem["code"] if problem else None,
        "reason": problem["message"] if problem else None,
        "credits": course.get("credits", 0) if course else 0,
        "schedule": section.get("schedule", []) if section else [],
    }
