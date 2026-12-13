"""Scheduled report, part 2: how full each course section is."""
from boto3.dynamodb.conditions import Key

from common import config, repository
from common.lambda_utils import lambda_handler, logger


def percentage(part, whole):
    return round(float(part) * 100 / float(whole), 1) if whole else 0.0


def describe(section, course_name):
    capacity = section.get("capacity", 0)
    enrolled = section.get("enrolledCount", 0)
    return {
        "courseId": section["courseId"],
        "courseName": course_name,
        "sectionId": section["sectionId"],
        "capacity": capacity,
        "enrolled": enrolled,
        "remaining": max(capacity - enrolled, 0),
        "occupancyPercent": percentage(enrolled, capacity),
        "full": enrolled >= capacity,
    }


@lambda_handler
def handler(event, context):
    semester = event.get("semester") or config.active_semester()
    sections = repository.query_all(
        "SECTIONS_TABLE", KeyConditionExpression=Key("semester").eq(semester))
    names = {course_id: (repository.get_course(course_id) or {}).get("courseName", course_id)
             for course_id in {section["courseId"] for section in sections}}

    rows = [describe(section, names[section["courseId"]]) for section in sections]
    capacity = sum(row["capacity"] for row in rows)
    enrolled = sum(row["enrolled"] for row in rows)
    logger.info("Occupancy of %d sections in %s", len(rows), semester)
    return {
        "semester": semester,
        "sections": rows,
        "fullSections": [f"{row['courseId']}#{row['sectionId']}"
                         for row in rows if row["full"]],
        "totals": {
            "sections": len(rows),
            "capacity": capacity,
            "enrolled": enrolled,
            "occupancyPercent": percentage(enrolled, capacity),
        },
    }
