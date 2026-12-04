"""Store immutable mapping revisions scoped to an upload destination and source."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any

from sqlalchemy import text

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.datasources.models import Dataset


@dataclass(frozen=True)
class MappingScope:
    dataset_id: int
    department_id: int | None
    domain: str
    source_system_id: int
    source_type: str
    workflow: str
    contract_fingerprint: str

    @classmethod
    def from_dataset(
        cls, dataset: Dataset, source_type: str, workflow: str, contract_fingerprint: str
    ) -> MappingScope:
        assert dataset.source_system_id is not None
        return cls(
            dataset.dataset_id,
            dataset.owner_department_id,
            dataset.domain,
            dataset.source_system_id,
            source_type,
            workflow,
            contract_fingerprint,
        )


_SCOPE = """
    dataset_id = :dataset_id AND department_id IS NOT DISTINCT FROM :department_id
    AND domain = :domain AND source_system_id = :source_system_id
    AND source_type = :source_type AND workflow = :workflow
    AND contract_fingerprint = :contract_fingerprint
"""


async def revisions(
    db: AsyncSession, scope: MappingScope, *, limit: int = 1, offset: int = 0
) -> list[dict[str, Any]]:
    rows = await db.execute(
        text(f"""
            SELECT revision, configuration, changed_by, change_reason, changed_at
            FROM app.import_mapping_revision
            WHERE {_SCOPE}
            ORDER BY revision DESC LIMIT :limit OFFSET :offset
        """),
        {**asdict(scope), "limit": limit, "offset": offset},
    )
    return [dict(row) for row in rows.mappings()]


async def workbook_revisions(
    db: AsyncSession,
    domains: frozenset[str] | None,
    fingerprints: dict[str, str],
    source_type: str = "EXCEL",
) -> dict[str, list[dict[str, Any]]]:
    rows = await db.execute(
        text("""
            SELECT DISTINCT ON (r.dataset_id, r.workflow)
                r.workflow, r.revision, r.configuration
            FROM app.import_mapping_revision r
            JOIN app.dataset d ON d.dataset_id = r.dataset_id
                AND d.domain = r.domain AND d.source_system_id = r.source_system_id
                AND d.owner_department_id IS NOT DISTINCT FROM r.department_id
            JOIN app.data_layer l ON l.data_layer_id = d.data_layer_id
            JOIN app.source_system s ON s.source_system_id = d.source_system_id
            WHERE r.source_type = :source_type AND d.status = 'ACTIVE'
                AND l.layer_code = 'BRONZE' AND s.is_active
                AND (CAST(:domains AS text[]) IS NULL OR d.domain = ANY(CAST(:domains AS text[])))
                AND (d.upload_import_types IS NULL OR jsonb_exists(d.upload_import_types, r.workflow))
                AND r.contract_fingerprint = CAST(:fingerprints AS jsonb) ->> r.workflow
            ORDER BY r.dataset_id, r.workflow, r.revision DESC
        """),
        {
            "domains": sorted(domains) if domains is not None else None,
            "source_type": source_type,
            "fingerprints": json.dumps(fingerprints),
        },
    )
    by_workflow: dict[str, list[dict[str, Any]]] = {}
    for row in rows.mappings():
        by_workflow.setdefault(row["workflow"], []).append(dict(row))
    return by_workflow


async def lock_configuration(db: AsyncSession, scope: MappingScope) -> None:
    # Use the FK parent as the transaction lock, including when the first revision is absent.
    await db.execute(
        text("SELECT dataset_id FROM app.dataset WHERE dataset_id = :dataset_id FOR UPDATE"),
        {"dataset_id": scope.dataset_id},
    )


async def append_revision(
    db: AsyncSession,
    scope: MappingScope,
    configuration: dict[str, Any],
    actor: str,
    reason: str,
) -> int:
    row = await db.execute(
        text("""
            INSERT INTO app.import_mapping_revision (
                dataset_id, department_id, domain, source_system_id, source_type, workflow,
                contract_fingerprint, revision, configuration, changed_by, change_reason
            )
            SELECT CAST(:dataset_id AS bigint), CAST(:department_id AS bigint), :domain,
                CAST(:source_system_id AS bigint), CAST(:source_type AS varchar),
                CAST(:workflow AS varchar), CAST(:contract_fingerprint AS char(64)),
                COALESCE(MAX(revision), 0) + 1,
                CAST(:configuration AS jsonb), :actor, :reason
            FROM app.import_mapping_revision
            WHERE dataset_id = :dataset_id AND source_type = :source_type
                AND workflow = :workflow AND contract_fingerprint = :contract_fingerprint
            RETURNING revision
        """),
        {
            **asdict(scope),
            "configuration": json.dumps(configuration, ensure_ascii=False),
            "actor": actor,
            "reason": reason,
        },
    )
    return int(row.scalar_one())
