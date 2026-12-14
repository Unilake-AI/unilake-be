"""Resolve existing business rows by a configured compound foreign key."""

from __future__ import annotations

import json
from itertools import islice
from typing import TYPE_CHECKING

from sqlalchemy import select, tuple_

from app.modules.ingestion.reference_lookup import REFERENCES
from app.repositories.business_identity import IDENTITIES, MODELS, canonical

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

    from app.modules.ingestion.business_imports import WorkbookKey

CODES = {reference.entity: reference.code for reference in REFERENCES}


def existing_compound_keys(
    connection: Connection,
    key: WorkbookKey,
    namespace: int | None,
    values: set[tuple[str, ...]],
) -> set[tuple[str, ...]]:
    if not values:
        return set()
    base = MODELS[key.entity]
    joined = base
    columns = []
    identity_positions = []
    for index, (_, catalog) in enumerate(key.fields):
        target = MODELS[catalog]
        foreign = next(foreign for foreign in base.foreign_keys if foreign.column.table is target)
        if catalog == "applicant":
            joined = joined.join(
                IDENTITIES,
                (IDENTITIES.c.target_key["applicant_id"].as_integer() == foreign.parent)
                & (IDENTITIES.c.entity == "applicant")
                & (IDENTITIES.c.namespace == str(namespace)),
            )
            columns.append(IDENTITIES.c.source_key)
            identity_positions.append(index)
        else:
            joined = joined.join(target, foreign.parent == foreign.column)
            columns.append(target.c[CODES[catalog]])
    result = set()
    pending = iter(values)
    while batch := list(islice(pending, 500)):
        encoded = [
            tuple(
                canonical([value]) if index in identity_positions else value
                for index, value in enumerate(row)
            )
            for row in batch
        ]
        for row in connection.execute(
            select(*columns).select_from(joined).where(tuple_(*columns).in_(encoded))
        ):
            result.add(
                tuple(
                    json.loads(value)[0] if index in identity_positions else value
                    for index, value in enumerate(row)
                )
            )
    return result
