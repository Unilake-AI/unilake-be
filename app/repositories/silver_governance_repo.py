"""Production admission checks and durable owner approval evidence.

Lock order: profile -> approval -> owner grant. Publication holds these locks
until its head transaction commits, so edit/revoke cannot race the final check.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import UTC
from typing import Any, NoReturn

from sqlalchemy import select, text
from sqlalchemy.engine import Connection

from app.core.config import settings
from app.core.exceptions import AppException
from app.core.roles import MANAGER_SCOPES
from app.modules.auth.models import Role, UserRole
from app.modules.datasources.models import Dataset
from app.modules.pipeline.contracts.automation import AUTOMATIC_RECIPE_VERSION
from app.modules.pipeline.contracts.identity import digest
from app.modules.pipeline.models.profiles import (
    SilverDomainOwner,
    SilverProfileApproval,
    SilverProfileRevision,
    SilverSourceProfile,
)
from app.modules.pipeline.repositories.object_metadata import configuration, metadata_lock
from app.modules.pipeline.services.source_profiles import SourceProfile
from app.modules.users.models import Assignment, Department, Employee, User
from app.repositories.department_access_repo import current_assignment_conditions


def approval_required() -> bool:
    # Unknown environments fail closed as well. No production bypass switch.
    return settings.app_env.strip().lower() not in {"development", "test", "local"}


def reject(code: str, status: int = 409) -> NoReturn:
    raise AppException(
        "Cấu hình chưa đủ điều kiện phê duyệt/công bố", code=code, status_code=status
    )


def eligible_managers(role: str, department: str):
    return (
        select(User.app_user_id, User.username, Department.department_name)
        .join(UserRole, UserRole.app_user_id == User.app_user_id)
        .join(Role, Role.role_id == UserRole.role_id)
        .join(Employee, Employee.employee_id == User.employee_id)
        .join(Assignment, Assignment.employee_id == Employee.employee_id)
        .join(Department, Department.department_id == Assignment.department_id)
        .where(
            Role.role_code == role,
            Department.department_code == department,
            *current_assignment_conditions(),
        )
    )


def account_names(connection: Connection, actor_ids: set[int]) -> dict[int, str]:
    if not actor_ids:
        return {}
    rows = connection.execute(
        select(User.app_user_id, User.username).where(User.app_user_id.in_(actor_ids))
    )
    return dict(rows.all())


def manager_authorized(connection: Connection, user_id: str, domain: str) -> bool:
    scope = next(
        ((role, code) for role, (name, code) in MANAGER_SCOPES.items() if name == domain), None
    )
    if scope is None or not user_id.isdecimal():
        return False
    found = connection.execute(
        eligible_managers(*scope)
        .where(User.app_user_id == int(user_id))
        .with_for_update(read=True, of=(User, UserRole, Employee, Assignment, Department))
    ).first()
    return found is not None


def review_dataset(connection, definition: dict[str, Any]) -> str | None:
    domain = definition["domain"]
    department = next((code for area, code in MANAGER_SCOPES.values() if area == domain), None)
    if department is None:
        return None
    return connection.scalar(
        select(Dataset.dataset_name)
        .join(Department, Department.department_id == Dataset.owner_department_id)
        .where(
            Dataset.dataset_id == definition["dataset_id"],
            Dataset.domain == domain,
            Dataset.status == "ACTIVE",
            Department.department_code == department,
            Department.status == "ACTIVE",
        )
        .with_for_update(read=True, of=(Dataset, Department))
    )


def require_manager(connection: Connection, user_id: str, domain: str) -> None:
    if not manager_authorized(connection, user_id, domain):
        reject("SILVER_DOMAIN_OWNER_REQUIRED", 403)


def lock_profile(connection: Connection, profile_id: str) -> dict[str, Any]:
    if connection.dialect.name != "sqlite":
        metadata_lock(connection, "configuration")
        item = configuration(connection)["profiles"].get(profile_id)
        if item is None:
            reject("SILVER_REGISTERED_PROFILE_REQUIRED")
        return dict(item)
    row = (
        connection.execute(
            select(SilverSourceProfile)
            .where(SilverSourceProfile.profile_id == profile_id)
            .with_for_update()
        )
        .mappings()
        .first()
    )
    if row is None:
        reject("SILVER_REGISTERED_PROFILE_REQUIRED")
    return dict(row)


def approved_evidence(
    connection: Connection,
    profile_id: str,
    fingerprint: str,
    *,
    partial: bool = False,
    expected: dict[str, Any] | None = None,
) -> dict[str, Any]:
    current = lock_profile(connection, profile_id)
    if current["fingerprint"] != fingerprint:
        reject("SILVER_PROFILE_REVISION_CONFLICT")
    if connection.dialect.name != "sqlite":
        revision = configuration(connection)["revisions"].get(f"{profile_id}:{current['revision']}")
    else:
        revision = (
            connection.execute(
                select(SilverProfileRevision).where(
                    SilverProfileRevision.profile_id == profile_id,
                    SilverProfileRevision.revision == current["revision"],
                )
            )
            .mappings()
            .first()
        )
    if revision is None or revision["fingerprint"] != fingerprint:
        reject("SILVER_PROFILE_HISTORY_REQUIRED")
    profile = SourceProfile.model_validate(revision["definition"])
    if profile.fingerprint != fingerprint or current["definition"] != revision["definition"]:
        reject("SILVER_PROFILE_INTEGRITY_ERROR")
    if connection.dialect.name != "sqlite":
        approval = configuration(connection)["approvals"].get(f"{profile_id}:{current['revision']}")
    else:
        approval = (
            connection.execute(
                select(SilverProfileApproval)
                .where(
                    SilverProfileApproval.profile_id == profile_id,
                    SilverProfileApproval.revision == current["revision"],
                )
                .with_for_update()
            )
            .mappings()
            .first()
        )
    if approval is None or approval["revoked_at"] is not None:
        reject("SILVER_PROFILE_APPROVAL_REQUIRED")
    if connection.dialect.name != "sqlite":
        grant = configuration(connection)["grants"].get(approval["grant_id"])
        if grant is None:
            reject("SILVER_DOMAIN_OWNER_REQUIRED", 403)
    else:
        grant = (
            connection.execute(
                select(SilverDomainOwner)
                .where(
                    SilverDomainOwner.grant_id == approval["grant_id"],
                )
                .with_for_update()
            )
            .mappings()
            .one()
        )
    if (
        grant["revoked_at"] is not None
        or grant["domain"] != profile.domain
        or grant["user_id"] != approval["approved_by"]
        or approval["approved_by"] == revision["created_by"]
    ):
        reject("SILVER_DOMAIN_OWNER_REQUIRED", 403)
    require_manager(connection, approval["approved_by"], profile.domain)
    if partial and not approval["allow_partial_publication"]:
        reject("SILVER_PARTIAL_PUBLICATION_NOT_APPROVED")
    evidence = {
        "status": "APPROVED",
        "profile_id": profile_id,
        "revision": current["revision"],
        "fingerprint": fingerprint,
        "rule_version": profile.rule_version,
        "grant_id": grant["grant_id"],
        "approved_by": approval["approved_by"],
        "approved_at": (
            approval["approved_at"].replace(tzinfo=UTC)
            if approval["approved_at"].tzinfo is None
            else approval["approved_at"].astimezone(UTC)
        ).isoformat(),
        "evidence": approval["evidence"],
        "allow_partial_publication": approval["allow_partial_publication"],
        "mapping_key": asdict(profile.key()),
        "scope": f"production:{profile.scope}",
        "schema_fingerprint": digest(profile.contracts),
    }
    if expected is not None and evidence != expected:
        reject("SILVER_APPROVAL_EVIDENCE_CHANGED")
    return evidence


def authorize_manifest(connection: Connection, manifest: dict[str, Any]) -> None:
    if manifest.get("governance", {}).get("automatic_recipe") is not None:
        authorize_automatic_manifest(connection, manifest)
        return
    proofs = manifest.get("governance", {}).get("profile_approvals")
    if not isinstance(proofs, list) or not proofs:
        reject("SILVER_SNAPSHOT_APPROVAL_REQUIRED")
    recheck_approvals(connection, proofs)
    for proof in sorted(proofs, key=lambda item: item["profile_id"]):
        if (
            proof["scope"] != manifest["scope"]
            or proof["schema_fingerprint"] != manifest["schema_fingerprint"]
        ):
            reject("SILVER_APPROVAL_SCOPE_MISMATCH")
    # Every contributing batch must match a reviewed mapping, including retained parent rows.
    for artifact in manifest["entities"].values():
        if artifact["rows"] and not artifact.get("lineage"):
            reject("SILVER_APPROVED_LINEAGE_REQUIRED")
        for batch in artifact.get("lineage", []):
            if not any(proof["mapping_key"] == batch["key"] for proof in proofs):
                reject("SILVER_APPROVED_LINEAGE_REQUIRED")
    if manifest.get("quarantine_report"):
        for batches in manifest["updated_lineage"].values():
            for batch in batches:
                if not any(
                    proof["mapping_key"] == batch["key"] and proof["allow_partial_publication"]
                    for proof in proofs
                ):
                    reject("SILVER_PARTIAL_PUBLICATION_NOT_APPROVED")
        check = manifest.get("partial_key_check")
        if (
            not isinstance(check, dict)
            or check.get("version") != "partial-key-safety-v1"
            or check.get("status") != "PASSED"
            or check.get("blockers") != []
            or not any(proof["rule_version"] == check.get("rule_version") for proof in proofs)
        ):
            reject("SILVER_PARTIAL_KEY_CHECK_REQUIRED")


def authorize_automatic_manifest(connection: Connection, manifest: dict[str, Any]) -> None:
    """Quy tắc hệ thống phải khớp việc đã chốt, cấu trúc và từng bằng chứng Bronze."""
    proof = manifest["governance"]["automatic_recipe"]
    if not isinstance(proof, dict) or proof.get("recipe_version") != AUTOMATIC_RECIPE_VERSION:
        reject("SILVER_AUTOMATIC_RECIPE_INVALID")
    row = (
        connection.execute(
            text("""SELECT j.*,j.lease_expires_at>clock_timestamp() AS leased
        FROM app.auto_pipeline_job j WHERE job_id=:id FOR SHARE"""),
            {"id": proof.get("job_id")},
        )
        .mappings()
        .first()
    )
    if row is None:
        reject("SILVER_AUTOMATIC_RECIPE_INVALID")
    policy = row["policy"]
    if (
        policy.get("mode") != "automatic"
        or policy.get("recipe_version") != AUTOMATIC_RECIPE_VERSION
    ):
        reject("SILVER_AUTOMATIC_RECIPE_INVALID")
    profile = SourceProfile.model_validate(policy.get("profile_definition"))
    if (
        profile.identity_mode != "source"
        or profile.version != AUTOMATIC_RECIPE_VERSION
        or proof.get("profile_fingerprint") != profile.fingerprint
        or policy.get("profile_fingerprint") != profile.fingerprint
        or profile.dataset_id != row["dataset_id"]
        or manifest["scope"] != "production:" + profile.scope
        or manifest["schema_fingerprint"] != digest(profile.contracts)
        or manifest.get("quarantine_report")
    ):
        reject("SILVER_AUTOMATIC_RECIPE_INVALID")
    if row["status"] == "RUNNING" and row["leased"]:
        pass  # Publication callback kiểm tra lease_token trước khi commit cùng kết quả job.
    elif (
        row["status"] == "SUCCESS"
        and (row["result"] or {}).get("publication", {}).get("snapshot_id")
        == manifest["snapshot_id"]
    ):
        pass
    else:
        reject("SILVER_AUTOMATIC_RECIPE_INVALID")
    for artifact in manifest["entities"].values():
        if artifact["rows"] and not artifact.get("lineage"):
            reject("SILVER_APPROVED_LINEAGE_REQUIRED")
        for batch in artifact.get("lineage", []):
            provenance = batch.get("provenance") or {}
            if (
                batch["key"] != asdict(profile.key())
                or provenance.get("ingestion_job_id") != row["ingestion_job_id"]
                or provenance.get("content_sha256") != row["bronze_input"].get("sha256")
                or provenance.get("object_version_id") != row["bronze_input"].get("version_id")
                or provenance.get("source_ref") != row["bronze_input"].get("uri")
            ):
                reject("SILVER_APPROVED_LINEAGE_REQUIRED")


def recheck_approvals(connection: Connection, proofs: list[dict[str, Any]]) -> None:
    ordered = sorted(proofs, key=lambda item: item["profile_id"])
    if connection.dialect.name != "sqlite":
        metadata_lock(connection, "configuration")
        for proof in ordered:
            approved_evidence(connection, proof["profile_id"], proof["fingerprint"], expected=proof)
        return
    # Lock ALL profiles before touching a shared owner grant; two profiles can
    # have the same owner and must not invert profile/grant lock order.
    for proof in ordered:
        lock_profile(connection, proof["profile_id"])
    for proof in ordered:
        connection.execute(
            select(SilverProfileApproval)
            .where(
                SilverProfileApproval.profile_id == proof["profile_id"],
                SilverProfileApproval.revision == proof["revision"],
            )
            .with_for_update()
        ).all()
    for grant_id in sorted({proof["grant_id"] for proof in ordered}):
        connection.execute(
            select(SilverDomainOwner)
            .where(
                SilverDomainOwner.grant_id == grant_id,
            )
            .with_for_update()
        ).all()
    for proof in ordered:
        approved_evidence(connection, proof["profile_id"], proof["fingerprint"], expected=proof)
