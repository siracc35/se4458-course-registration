"""The three reporting functions."""
import json

import boto3

from conftest import SEMESTER, invoke


def build_report():
    return invoke("generate_report", {
        "semester": SEMESTER,
        "registrations": invoke("report_registrations", {"semester": SEMESTER}),
        "occupancy": invoke("report_occupancy", {"semester": SEMESTER})})


def read(key):
    return boto3.client("s3").get_object(
        Bucket="reports-bucket", Key=key)["Body"].read().decode()


def test_empty_semester_gives_a_report_of_zeros(db):
    result = build_report()

    report = json.loads(read(f"reports/{SEMESTER}/latest.json"))
    assert report["registrations"]["totalProcessed"] == 0
    assert report["registrations"]["topRejectionReasons"] == []
    assert report["occupancy"]["sections"] == []
    assert report["occupancy"]["totals"]["occupancyPercent"] == 0
    assert report["sincePreviousReport"] is None
    assert len(result["keys"]) == 4
    assert "<h1>" in read(result["keys"][1])


def test_counts_occupancy_and_changes(catalogue):
    catalogue.section("SE4458", capacity=4, enrolled=1)
    catalogue.section("SE3355", capacity=2, enrolled=2)
    catalogue.registration("REG-1", status="APPROVED", duplicateAttempts=2)
    catalogue.registration("REG-2", status="PARTIALLY_APPROVED",
                           rejectedCourseCodes=["SECTION_FULL"])
    catalogue.registration("REG-3", status="REJECTED",
                           rejectionReasons=[{"code": "OUTSTANDING_TUITION"}])
    catalogue.registration("REG-4", status="REJECTED",
                           rejectedCourseCodes=["SECTION_FULL"],
                           notificationStatus="FAILED")
    catalogue.registration("REG-5", status="FAILED")
    catalogue.registration("REG-6")
    build_report()
    catalogue.registration("REG-7", status="APPROVED")

    result = build_report()

    report = json.loads(read(f"reports/{SEMESTER}/latest.json"))
    summary = report["registrations"]
    assert summary == {
        "semester": SEMESTER, "totalProcessed": 6, "approved": 2,
        "partiallyApproved": 1, "rejected": 2, "failed": 1, "inProgress": 1,
        "duplicateAttempts": 2, "notificationFailures": 1,
        "topRejectionReasons": [{"code": "SECTION_FULL", "count": 2},
                                {"code": "OUTSTANDING_TUITION", "count": 1}]}
    assert report["sincePreviousReport"]["totalProcessed"] == 1
    assert report["sincePreviousReport"]["approved"] == 1

    sections = {s["courseId"]: s for s in report["occupancy"]["sections"]}
    assert (sections["SE4458"]["enrolled"], sections["SE4458"]["remaining"],
            sections["SE4458"]["occupancyPercent"]) == (1, 3, 25.0)
    assert sections["SE3355"]["full"] and sections["SE4458"]["courseName"] == "Name SE4458"
    assert report["occupancy"]["fullSections"] == ["SE3355#01"]
    csv_key = next(k for k in result["keys"] if k.endswith(".csv"))
    assert "SE3355,Name SE3355,01,2,2,0,100.0,True" in read(csv_key)
