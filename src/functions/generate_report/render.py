"""HTML and CSV views of the report."""
import csv
import io
from html import escape

COLUMNS = [
    ("courseId", "Course"), ("courseName", "Name"), ("sectionId", "Section"),
    ("capacity", "Capacity"), ("enrolled", "Enrolled"), ("remaining", "Remaining"),
    ("occupancyPercent", "Occupancy %"), ("full", "Full"),
]
SUMMARY = [
    ("totalProcessed", "Processed requests"), ("approved", "Fully approved"),
    ("partiallyApproved", "Partially approved"), ("rejected", "Rejected"),
    ("failed", "Failed"), ("inProgress", "In progress"),
    ("duplicateAttempts", "Duplicate attempts"),
    ("notificationFailures", "Failed notifications"),
]


def to_csv(report):
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([title for _, title in COLUMNS])
    for row in report["occupancy"]["sections"]:
        writer.writerow([row[name] for name, _ in COLUMNS])
    return output.getvalue()


def _table(header, rows):
    head = "".join(f"<th>{escape(str(cell))}</th>" for cell in header)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows)
    return f"<table><tr>{head}</tr>{body}</table>"


def to_html(report):
    registrations, occupancy = report["registrations"], report["occupancy"]
    summary = _table(["Measure", "Value"],
                     [[title, registrations[name]] for name, title in SUMMARY])
    reasons = _table(["Rejection reason", "Count"],
                     [[r["code"], r["count"]] for r in registrations["topRejectionReasons"]])
    sections = _table([title for _, title in COLUMNS],
                      [[row[name] for name, _ in COLUMNS] for row in occupancy["sections"]])
    full = ", ".join(occupancy["fullSections"]) or "none"
    return (
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>"
        "<title>Registration report</title><style>body{font-family:sans-serif}"
        "table{border-collapse:collapse;margin:1em 0}"
        "td,th{border:1px solid #999;padding:4px 10px;text-align:left}</style></head><body>"
        f"<h1>Course registration report {escape(report['semester'])}</h1>"
        f"<p>Generated at {escape(report['generatedAt'])}. "
        f"{escape(report['reportingPeriod'])}.</p>"
        f"<h2>Requests</h2>{summary}<h2>Top rejection reasons</h2>{reasons}"
        f"<h2>Sections</h2><p>Full sections: {escape(full)}</p>{sections}"
        "</body></html>"
    )
