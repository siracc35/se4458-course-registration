"""DynamoDB reads shared by the functions. Writes live with the function that owns them."""
from boto3.dynamodb.conditions import Key

from common.aws import table


def _get(env_var, key, consistent=False):
    return table(env_var).get_item(Key=key, ConsistentRead=consistent).get("Item")


def query_all(env_var, **arguments):
    """Query and follow pagination."""
    items = []
    while True:
        page = table(env_var).query(**arguments)
        items.extend(page["Items"])
        if "LastEvaluatedKey" not in page:
            return items
        arguments["ExclusiveStartKey"] = page["LastEvaluatedKey"]


def section_key(course_id, section_id):
    return f"{course_id}#{section_id}"


def enrolment_key(semester, course_id):
    return f"{semester}#{course_id}"


def get_student(student_id):
    return _get("STUDENTS_TABLE", {"studentId": student_id})


def get_course(course_id):
    return _get("COURSES_TABLE", {"courseId": course_id})


def get_section(semester, course_id, section_id):
    key = {"semester": semester, "sectionKey": section_key(course_id, section_id)}
    return _get("SECTIONS_TABLE", key)


def get_history(student_id, course_id):
    return _get("HISTORY_TABLE", {"studentId": student_id, "courseId": course_id})


def get_enrolment(student_id, semester, course_id):
    key = {"studentId": student_id,
           "enrollmentKey": enrolment_key(semester, course_id)}
    return _get("ENROLLMENTS_TABLE", key)


def list_enrolments(student_id, semester=None):
    """A student's enrolments, for one semester or all of them."""
    condition = Key("studentId").eq(student_id)
    if semester is not None:
        condition &= Key("enrollmentKey").begins_with(f"{semester}#")
    return query_all("ENROLLMENTS_TABLE",
                     KeyConditionExpression=condition, ConsistentRead=True)


def get_load(student_id, semester):
    return _get("LOADS_TABLE", {"studentId": student_id, "semester": semester},
                consistent=True)


def get_registration(registration_id):
    return _get("REGISTRATIONS_TABLE", {"registrationId": registration_id},
                consistent=True)


def list_items(registration_id):
    return query_all("ITEMS_TABLE", ConsistentRead=True,
                     KeyConditionExpression=Key("registrationId").eq(registration_id))
