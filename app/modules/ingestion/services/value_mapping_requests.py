"""Review proposed aliases for a concrete import destination before saving a revision."""

from __future__ import annotations

import json
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import text

from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import ImportOptions, value_key, value_labels
from app.modules.ingestion.mapping_engine import normalized_name, resolve, selected_configuration
from app.modules.ingestion.services.mapping_configuration import (
    MappingSettings,
    destination_scope,
    invalid_configuration,
    validate_settings,
)
from app.repositories import import_mapping_repo as repository

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.modules.ingestion.business_imports import ImportContract


class ValueMappingProposal(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    field: str = Field(min_length=1, max_length=100)
    source_value: str = Field(min_length=1, max_length=500)
    target_value: str = Field(min_length=1, max_length=500)
    kind: Literal["VALUE", "HEADER"] = "VALUE"


class ValueMappingReview(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    decision: Literal["APPROVED", "REJECTED"]
    reason: str = Field(min_length=1, max_length=300)


def merge_alias(
    contract: ImportContract, proposal: ValueMappingProposal, previous: dict[str, Any]
) -> dict[str, Any]:
    if proposal.kind == "HEADER":
        return merge_header_alias(contract, proposal, previous)
    field = next((f for f in contract.fields if f.name == proposal.field and not f.private), None)
    if field is None or not (field.accepted_values or field.kind == "boolean"):
        raise invalid_configuration()
    fixed = dict(contract.fixed_values).get(field.name)
    targets = {fixed} if fixed else set(value_labels(field).values())
    if (
        proposal.target_value not in targets
        or not value_key(proposal.source_value)
        or "\x00" in proposal.source_value
    ):
        raise invalid_configuration()
    config = previous.get("configuration", {})
    dictionaries = {name: dict(values) for name, values in config.get("value_aliases", {}).items()}
    aliases = dictionaries.setdefault(field.name, {})
    existing = value_labels(field, aliases).get(value_key(proposal.source_value))
    if existing and existing != proposal.target_value:
        raise AppException(
            "Giá trị đã có ánh xạ khác. Hãy kiểm tra phiên bản mới nhất.",
            code="VALUE_MAPPING_CONFLICT",
            status_code=409,
        )
    if existing is None:
        aliases[proposal.source_value] = proposal.target_value
    return validate_settings(
        contract,
        MappingSettings(
            revision=previous.get("revision", 0),
            reason="Value mapping request",
            aliases=config.get("aliases", {}),
            synonyms=config.get("synonyms", {}),
            extensions=config.get("extensions", []),
            value_aliases=dictionaries,
        ),
        config,
    )


def merge_header_alias(
    contract: ImportContract, proposal: ValueMappingProposal, previous: dict[str, Any]
) -> dict[str, Any]:
    key = normalized_name(proposal.source_value)
    if not key or "\x00" in proposal.source_value or proposal.field != proposal.target_value:
        raise invalid_configuration()
    config = previous.get("configuration", {})
    aliases = dict(config.get("aliases", {}))
    configured = selected_configuration(
        {"revision": previous.get("revision", 0), "configuration": config}
    )
    layout = resolve(
        contract, [proposal.source_value], ImportOptions(import_type=contract.name), configured
    )
    owners = set(layout.mapping)
    owners.update(
        item["field"] for item in layout.issues if item["code"] == "IMPORT_MAPPING_AMBIGUOUS"
    )
    owners.update(
        target for group in ("aliases", "synonyms") if (target := configured[group].get(key))
    )
    if owners - {proposal.field}:
        raise AppException(
            "Tên cột đã được dùng cho một trường khác.",
            code="HEADER_MAPPING_CONFLICT",
            status_code=409,
        )
    if not owners:
        aliases[proposal.source_value] = proposal.field
    return validate_settings(
        contract,
        MappingSettings(
            revision=previous.get("revision", 0),
            reason="Header mapping request",
            aliases=aliases,
            synonyms=config.get("synonyms", {}),
            extensions=config.get("extensions", []),
        ),
        config,
    )


SCOPE = "dataset_id=:dataset_id AND source_type=:source_type AND workflow=:workflow AND scope=CAST(:scope AS jsonb)"
DETAILS = "request_id, kind, field, source_value, target_value, requested_by, status, revision, created_at"


async def pending_value_mapping_scopes(db: AsyncSession, offset: int) -> list[dict[str, Any]]:
    result = await db.execute(
        text("""
        SELECT p.dataset_id, d.dataset_name, p.source_type, p.workflow, count(*) AS pending_count
        FROM app.value_mapping_request p JOIN app.dataset d USING(dataset_id)
        WHERE p.status='PENDING' AND d.status='ACTIVE'
          AND (d.upload_import_types IS NULL OR jsonb_exists(d.upload_import_types, p.workflow))
        GROUP BY p.dataset_id,d.dataset_name,p.source_type,p.workflow
        ORDER BY min(p.request_id) LIMIT 50 OFFSET :offset
    """),
        {"offset": offset},
    )
    return [dict(row) for row in result.mappings()]


async def value_mapping_requests(
    db: AsyncSession,
    user: dict[str, Any],
    dataset_id: int,
    source_type: str,
    workflow: str,
    *,
    proposal: ValueMappingProposal | None = None,
    review: ValueMappingReview | None = None,
    request_id: int | None = None,
) -> Any:
    scope, contract = await destination_scope(db, user, dataset_id, source_type, workflow)
    params = {
        "dataset_id": dataset_id,
        "source_type": source_type,
        "workflow": workflow,
        "scope": json.dumps(asdict(scope)),
        "actor": str(user["sub"]),
    }
    if proposal is None and review is None:
        rows = await db.execute(
            text(
                f"SELECT {DETAILS} FROM app.value_mapping_request WHERE {SCOPE} AND status='PENDING' ORDER BY request_id LIMIT 100"
            ),
            params,
        )
        return [dict(row) for row in rows.mappings()]

    await repository.lock_configuration(db, scope)
    rows = await repository.revisions(db, scope)
    previous = rows[0] if rows else {}
    if proposal is not None:
        merge_alias(contract, proposal, previous)
        key = (
            "HEADER:" + normalized_name(proposal.source_value)
            if proposal.kind == "HEADER"
            else value_key(proposal.source_value)
        )
        params.update(proposal.model_dump(), value_key=key)
        existing = (
            (
                await db.execute(
                    text(f"""
            SELECT {DETAILS} FROM app.value_mapping_request WHERE {SCOPE} AND status='PENDING'
              AND field=:field AND kind=:kind AND value_key=:value_key AND requested_by=:actor
        """),
                    params,
                )
            )
            .mappings()
            .first()
        )
        if existing is not None:
            if existing["target_value"] != proposal.target_value:
                raise AppException(
                    "Bạn đã gửi đề xuất khác cho giá trị này.",
                    code="VALUE_MAPPING_CONFLICT",
                    status_code=409,
                )
            return dict(existing)
        row = (
            (
                await db.execute(
                    text(f"""
            INSERT INTO app.value_mapping_request (dataset_id,source_type,workflow,scope,kind,field,value_key,source_value,target_value,requested_by)
            VALUES (:dataset_id,:source_type,:workflow,CAST(:scope AS jsonb),:kind,:field,:value_key,:source_value,:target_value,:actor)
            RETURNING {DETAILS}
        """),
                    params,
                )
            )
            .mappings()
            .one()
        )
    else:
        assert review is not None
        params.update(request_id=request_id, status=review.decision, reason=review.reason)
        pending = (
            (
                await db.execute(
                    text(
                        f"SELECT {DETAILS} FROM app.value_mapping_request WHERE {SCOPE} AND request_id=:request_id AND status='PENDING'"
                    ),
                    params,
                )
            )
            .mappings()
            .first()
        )
        if pending is None:
            raise AppException(
                "Đề xuất không còn chờ duyệt.",
                code="VALUE_MAPPING_REQUEST_NOT_PENDING",
                status_code=409,
            )
        revision = None
        if review.decision == "APPROVED":
            requested = ValueMappingProposal(
                **{k: pending[k] for k in ("kind", "field", "source_value", "target_value")}
            )
            config = merge_alias(contract, requested, previous)
            revision = await repository.append_revision(
                db, scope, config, params["actor"], review.reason
            )
        params["revision"] = revision
        row = (
            (
                await db.execute(
                    text(f"""
            UPDATE app.value_mapping_request SET status=:status,review_note=:reason,reviewed_by=:actor,reviewed_at=now(), revision=:revision
            WHERE {SCOPE} AND request_id=:request_id RETURNING {DETAILS}
        """),
                    params,
                )
            )
            .mappings()
            .one()
        )
    await db.commit()
    return dict(row)
