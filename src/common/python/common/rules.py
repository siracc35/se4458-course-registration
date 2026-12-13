"""Business rules as pure functions: no AWS calls, same input gives same answer."""
import re

# Reason codes
INVALID_REQUEST = "INVALID_REQUEST"
STUDENT_NOT_FOUND = "STUDENT_NOT_FOUND"
STUDENT_NOT_ELIGIBLE = "STUDENT_NOT_ELIGIBLE"
OUTSTANDING_TUITION = "OUTSTANDING_TUITION"
INVALID_SEMESTER = "INVALID_SEMESTER"
SECTION_NOT_FOUND = "SECTION_NOT_FOUND"
DUPLICATE_COURSE_IN_REQUEST = "DUPLICATE_COURSE_IN_REQUEST"
ALREADY_COMPLETED = "ALREADY_COMPLETED"
ALREADY_ENROLLED = "ALREADY_ENROLLED"
PREREQUISITE_NOT_MET = "PREREQUISITE_NOT_MET"
SECTION_FULL = "SECTION_FULL"
TIMETABLE_CONFLICT = "TIMETABLE_CONFLICT"
CREDIT_LIMIT_EXCEEDED = "CREDIT_LIMIT_EXCEEDED"
# Marks a course that was reserved and then released after a technical failure
ROLLED_BACK = "ROLLED_BACK"
# Marks a course that a technical failure prevented from being processed
TECHNICAL_FAILURE = "TECHNICAL_FAILURE"

# Statuses
PROCESSING = "PROCESSING"
APPROVED = "APPROVED"
PARTIALLY_APPROVED = "PARTIALLY_APPROVED"
REJECTED = "REJECTED"
FAILED = "FAILED"

MAX_COURSES_PER_REQUEST = 8
_REGISTRATION_ID = re.compile(r"REG-[A-Za-z0-9-]{1,60}")
_STUDENT_ID = re.compile(r"STU-[0-9]{1,20}")
_SEMESTER = re.compile(r"[A-Za-z0-9-]{1,20}")
_CODE = re.compile(r"[A-Za-z0-9_-]{1,20}")  # course and section ids (no '#')


def reason(code, message):
    return {"code": code, "message": message}


def _matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


# ---------- request validation ----------

def is_valid_registration_id(value):
    return _matches(_REGISTRATION_ID, value)


def is_valid_semester(value):
    return _matches(_SEMESTER, value)


def parse_courses(payload):
    """Well-formed course entries, numbered in the order the student listed them."""
    courses = payload.get("courses")
    if not isinstance(courses, list):
        return []
    return [
        {"courseId": entry["courseId"], "sectionId": entry["sectionId"], "order": order}
        for order, entry in enumerate(courses[:MAX_COURSES_PER_REQUEST])
        if isinstance(entry, dict)
        and _matches(_CODE, entry.get("courseId"))
        and _matches(_CODE, entry.get("sectionId"))
    ]


def validate_request(payload):
    """Every problem found in the request; an empty list means it is valid."""
    if not isinstance(payload, dict):
        return [reason(INVALID_REQUEST, "The request must be a JSON object")]

    errors = []
    if not is_valid_registration_id(payload.get("registrationId")):
        errors.append("registrationId is missing or not like REG-1001")
    if not _matches(_STUDENT_ID, payload.get("studentId")):
        errors.append("studentId is missing or not like STU-101")
    if not is_valid_semester(payload.get("semester")):
        errors.append("semester is missing or malformed")

    courses = payload.get("courses")
    if not isinstance(courses, list) or not 1 <= len(courses) <= MAX_COURSES_PER_REQUEST:
        errors.append(f"courses must list 1 to {MAX_COURSES_PER_REQUEST} entries")
    elif len(parse_courses(payload)) != len(courses):
        errors.append("every course needs a valid courseId and sectionId")

    return [reason(INVALID_REQUEST, message) for message in errors]


# ---------- student-level checks ----------

def eligibility_reasons(student, semester, active_semester):
    reasons = []
    if student is None:
        reasons.append(reason(STUDENT_NOT_FOUND, "Student does not exist"))
    elif student.get("status") != "ACTIVE":
        reasons.append(reason(STUDENT_NOT_ELIGIBLE,
                              f"Student status is {student.get('status')}"))
    if semester != active_semester:
        reasons.append(reason(INVALID_SEMESTER,
                              f"Registration is only open for {active_semester}"))
    return reasons


def tuition_reasons(student):
    if student is None:
        return [reason(STUDENT_NOT_FOUND, "Student does not exist")]
    balance = student.get("tuitionBalance", 0)
    if balance > 0:
        return [reason(OUTSTANDING_TUITION, f"Outstanding tuition balance: {balance}")]
    return []


# ---------- course-level checks ----------

def has_passed(history_entry):
    return history_entry is not None and history_entry.get("status") == "PASSED"


def course_rejection(section, course, history, enrolment):
    """First rule a single course breaks, or None.

    history maps courseId to the student's academic record (or None);
    enrolment is this semester's enrolment in the same course, if any.
    """
    if section is None or course is None:
        return reason(SECTION_NOT_FOUND, "Course section is not offered this semester")
    course_id = course["courseId"]
    if has_passed(history.get(course_id)):
        return reason(ALREADY_COMPLETED, f"{course_id} has already been passed")
    if enrolment is not None:
        return reason(ALREADY_ENROLLED, f"Already enrolled in {course_id} this semester")
    missing = [p for p in course.get("prerequisites", []) if not has_passed(history.get(p))]
    if missing:
        return reason(PREREQUISITE_NOT_MET, f"Prerequisite not passed: {', '.join(missing)}")
    if section.get("enrolledCount", 0) >= section.get("capacity", 0):
        return reason(SECTION_FULL, "No seats left in this section")
    return None


def schedules_overlap(first, second):
    """Same day and intersecting hours. Back-to-back classes do not overlap."""
    return any(
        a["day"] == b["day"] and a["start"] < b["end"] and b["start"] < a["end"]
        for a in first
        for b in second
    )


def registered_credits(load, enrolments):
    if load is not None:
        return load.get("registeredCredits", 0)
    return sum(enrolment.get("credits", 0) for enrolment in enrolments)


def timetable_or_credit_rejection(course, taken, current_credits, max_credits):
    """Rules that depend on what else the student takes."""
    clash = next((other for other in taken
                  if schedules_overlap(course.get("schedule", []),
                                       other.get("schedule", []))), None)
    if clash is not None:
        return reason(TIMETABLE_CONFLICT, f"Timetable clashes with {clash['courseId']}")
    total = current_credits + course["credits"]
    if total > max_credits:
        return reason(CREDIT_LIMIT_EXCEEDED,
                      f"{total} credits would exceed the limit of {max_credits}")
    return None


def build_plan(course_checks, enrolments, current_credits, max_credits):
    """Walk the courses in the student's priority order and accept what still fits."""
    planned, rejected, seen = [], [], set()
    credits = current_credits
    for course in sorted(course_checks, key=lambda item: item["order"]):
        course_id = course["courseId"]
        if course_id in seen:
            problem = reason(DUPLICATE_COURSE_IN_REQUEST,
                             f"{course_id} is listed more than once")
        elif not course["eligible"]:
            problem = reason(course["reasonCode"], course["reason"])
        else:
            problem = timetable_or_credit_rejection(
                course, list(enrolments) + planned, credits, max_credits)
        seen.add(course_id)

        if problem is None:
            planned.append(course)
            credits += course["credits"]
        else:
            rejected.append({**course, "eligible": False,
                             "reasonCode": problem["code"], "reason": problem["message"]})
    return {"planned": planned, "rejected": rejected}


# ---------- final result ----------

def overall_status(items):
    approved = sum(1 for item in items if item["status"] == APPROVED)
    if approved == 0:
        return REJECTED
    return APPROVED if approved == len(items) else PARTIALLY_APPROVED


def unique_reasons(reasons):
    """Drop repeated codes (two checks can both report an unknown student)."""
    by_code = {}
    for entry in reasons:
        by_code.setdefault(entry["code"], entry)
    return list(by_code.values())
