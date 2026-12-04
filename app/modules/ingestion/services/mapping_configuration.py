"""Validate and select the configuration used for a specific import layout."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.core.exceptions import AppException
from app.modules.ingestion.business_imports import (
    ImportContract,
    ImportOptions,
    contract_for,
    fingerprint,
    value_key,
    value_labels,
)
from app.modules.ingestion.mapping_engine import normalized_name, resolve
from app.modules.ingestion.mapping_engine import selected_configuration as selected_configuration
from app.modules.ingestion.services.access import upload_domains
from app.modules.ingestion.services.dataset_policy import resolve_import_type
from app.repositories import import_mapping_repo as repository
from app.repositories.staff_dataset_repo import get_dataset

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

SourceKind = Literal["CSV", "EXCEL"]


class ProfileEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    key: str = Field(pattern=r"^[0-9a-f]{64}$")
    fields: dict[str, str] = Field(max_length=500)
    ignored: list[str] = Field(default_factory=list, max_length=500)


class MappingSettings(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    aliases: dict[str, str] = Field(default_factory=dict, max_length=500)
    synonyms: dict[str, str] = Field(default_factory=dict, max_length=500)
    value_aliases: dict[str, dict[str, str]] | None = Field(default=None, max_length=100)
    extensions: list[str] = Field(default_factory=list, max_length=500)
    revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=300)
    edit_profile: ProfileEdit | None = None
    remove_profile: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


def invalid_configuration() -> AppException:
    return AppException(
        "Cấu hình ánh xạ không hợp lệ", code="IMPORT_CONFIGURATION_INVALID", status_code=422
    )


async def destination_scope(
    db: AsyncSession, user: dict[str, Any], dataset_id: int, source_type: str, workflow: str
) -> tuple[repository.MappingScope, ImportContract]:
    dataset = await get_dataset(db, dataset_id, upload_domains(user))
    if dataset is None:
        raise AppException(
            "Bộ dữ liệu tiếp nhận không khả dụng.", code="UPLOAD_DATASET_INVALID", status_code=422
        )
    resolve_import_type(dataset.upload_import_types, workflow)
    from app.modules.ingestion.business_imports import ImportValidationError

    try:
        contract = contract_for(ImportOptions(import_type=workflow), dataset.domain)
    except ImportValidationError:
        raise invalid_configuration() from None
    return repository.MappingScope.from_dataset(
        dataset, source_type, workflow, fingerprint(contract.describe())
    ), contract


def validate_settings(
    contract: ImportContract, settings: MappingSettings, previous: dict[str, Any]
) -> dict[str, Any]:
    fields = {field.name for field in contract.fields}
    profiles = dict(previous.get("profiles", {}))
    if settings.remove_profile:
        if settings.remove_profile not in profiles:
            raise invalid_configuration()
        del profiles[settings.remove_profile]
    values: dict[str, Any] = {"profiles": profiles}
    for key in ("aliases", "synonyms"):
        configured = getattr(settings, key)
        entries = {normalized_name(name): target for name, target in configured.items()}
        if (
            len(entries) != len(configured)
            or any(not name or len(name) > 500 for name in entries)
            or any(len(name) > 500 or "\x00" in name for name in configured)
            or set(entries.values()) - fields
        ):
            raise invalid_configuration()
        values[key] = configured
    extensions = [normalized_name(name) for name in settings.extensions]
    if (
        any(not name or len(name) > 500 for name in extensions)
        or any(len(name) > 500 or "\x00" in name for name in settings.extensions)
        or len(set(extensions)) != len(extensions)
    ):
        raise invalid_configuration()
    values["extensions"] = settings.extensions
    configured_values = (
        settings.value_aliases
        if settings.value_aliases is not None
        else previous.get("value_aliases", {})
    )
    contract_fields = {field.name: field for field in contract.fields}
    fixed_values = dict(contract.fixed_values)
    for name, aliases in configured_values.items():
        field = contract_fields.get(name)
        if (
            field is None
            or not (field.accepted_values or field.kind == "boolean")
            or len(aliases) > 500
        ):
            raise invalid_configuration()
        builtin = value_labels(field)
        accepted = {fixed_values[name]} if name in fixed_values else set(builtin.values())
        keys = set()
        for raw, target in aliases.items():
            key = value_key(raw)
            if (
                not key
                or len(raw) > 500
                or "\x00" in raw
                or target not in accepted
                or key in keys
                or (key in builtin and builtin[key] != target)
            ):
                raise invalid_configuration()
            keys.add(key)
    if configured_values or settings.value_aliases is not None or "value_aliases" in previous:
        values["value_aliases"] = configured_values
    edit = settings.edit_profile
    if edit is not None:
        if edit.key not in profiles:
            raise invalid_configuration()
        columns = profiles[edit.key]["columns"]
        options = ImportOptions(
            import_type=contract.name,
            field_mapping=edit.fields,
            ignored_columns=edit.ignored,
            unmapped_policy="bronze",
        )
        updated = resolve(
            contract,
            columns,
            options,
            selected_configuration({"revision": settings.revision, "configuration": values}),
        )
        if updated.issues:
            raise invalid_configuration()
        profiles[edit.key] = {
            "columns": columns,
            "fields": updated.mapping,
            "ignored": edit.ignored,
        }
    return values
