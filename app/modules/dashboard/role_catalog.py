"""Allow-listed reports; public URLs are stable, not arbitrary query dispatch."""
from __future__ import annotations

REPORTS = {
    ("staff", "admissions"): (
        "overview", "work-queue", "registration-trend", "result-breakdown", "data-readiness",
    ),
    ("manager", "admissions"): (
        "overview", "conversion", "program-performance", "intake-trend", "bottlenecks",
    ),
    ("staff", "academic"): (
        "overview", "student-profile-checks", "section-readiness", "grade-completion", "data-readiness",
    ),
    ("manager", "academic"): (
        "overview", "student-scale", "learning-outcomes", "teaching-allocation", "attention-items",
    ),
    ("staff", "hr"): (
        "overview", "profile-completeness", "assignment-attention", "qualification-coverage", "data-readiness",
    ),
    ("manager", "hr"): (
        "overview", "workforce-distribution", "lecturer-profile", "assignment-horizon", "data-confidence",
    ),
    ("viewer", "university"): ("overview", "academic", "admissions", "hr", "data-availability"),
}

DOMAIN_FILTERS = {
    "admissions": {"year_label", "major_code", "method_code", "application_from", "application_through"},
    "academic": {"academic_year", "semester_code", "faculty_code", "major_code", "year_label"},
    "hr": {"department_code", "position_code"},
    "university": set(),
}


def supported_filters(audience, domain, report):
    allowed = {"dataset_id", "limit", "offset"}
    if audience == "viewer" or report in {"data-readiness", "data-confidence"}:
        return allowed
    allowed |= DOMAIN_FILTERS[domain]
    if report in {"registration-trend", "intake-trend"}:
        allowed.add("granularity")
    if domain == "hr":
        allowed.add("horizon_days")
    return allowed
