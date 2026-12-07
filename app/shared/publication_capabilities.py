"""Capabilities allowed to enter the approved, incremental publication workflow."""

from __future__ import annotations

from dataclasses import dataclass

from app.core.config import settings

CAPABILITY_VERSION = "publication-safety-v1"


@dataclass(frozen=True)
class PublicationCapability:
    contract: str
    domain: str
    entity: str
    target: str
    key: tuple[str, ...]
    isolatable_fields: frozenset[str]
    dependent_fields: tuple[tuple[str, str], ...] = ()
    guarded_statuses: frozenset[str] = frozenset()

    @property
    def code_prefix(self) -> str:
        return f"QUALITY_{self.target.upper()}"


CAPABILITIES = {
    item.contract: item
    for item in (
        PublicationCapability(
            "academic_course",
            "academic",
            "import_academic_course_v1",
            "course",
            ("course_code",),
            frozenset({"course_name", "credit_hours", "status"}),
            (
                ("class", "course_id"),
                ("curriculum_course", "course_id"),
                ("curriculum_course", "prerequisite_course_id"),
            ),
            frozenset({"RETIRED"}),
        ),
        PublicationCapability(
            "hr_position_catalog",
            "hr",
            "import_hr_position_catalog_v1",
            "position",
            ("position_code",),
            frozenset({"position_name", "position_level"}),
            (("assignment", "position_id"),),
        ),
        PublicationCapability(
            "academic_faculty",
            "academic",
            "import_academic_faculty_v2",
            "faculty",
            ("faculty_code",),
            frozenset({"faculty_name", "status"}),
            (("major", "faculty_id"),),
            frozenset({"DRAFT", "RETIRED"}),
        ),
    )
}


def enabled_capability(contract: str, dataset_id: int) -> PublicationCapability | None:
    capability = CAPABILITIES.get(contract)
    if capability is None:
        return None
    configured = settings.quality_review_datasets.get(contract, ())
    if dataset_id in configured or (
        contract == "academic_course" and dataset_id == settings.quality_course_pilot_dataset_id
    ):
        return capability
    return None


def manifest_capability(entity: str, business: dict) -> PublicationCapability | None:
    contract = (business.get("options") or {}).get("import_type")
    capability = CAPABILITIES.get(contract)
    version = business.get("publication_capability_version")
    if (
        capability is None
        or capability.entity != entity
        or (
            version != CAPABILITY_VERSION
            and not (contract == "academic_course" and version is None)
        )
    ):
        return None
    return capability
