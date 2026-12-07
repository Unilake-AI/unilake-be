"""Public contract for versioned business-file interpretation."""

from __future__ import annotations

from app.modules.ingestion.business_imports import CONTRACTS
from app.modules.ingestion.business_imports import PERSON as PERSON
from app.modules.ingestion.business_imports import ROW_VALUE_ISSUE_CODES as ROW_VALUE_ISSUE_CODES
from app.modules.ingestion.business_imports import VALUE_ALIASES as VALUE_ALIASES
from app.modules.ingestion.business_imports import ImportOptions as ImportOptions
from app.modules.ingestion.business_imports import ImportValidationError as ImportValidationError
from app.modules.ingestion.business_imports import contract_for as contract_for
from app.modules.ingestion.business_imports import detect_contract as detect_contract
from app.modules.ingestion.business_imports import fingerprint as fingerprint
from app.modules.ingestion.business_imports import header as header
from app.modules.ingestion.business_imports import normalize_row as normalize_row
from app.modules.ingestion.business_imports import normalize_value as normalize_value
from app.modules.ingestion.business_imports import packed as packed
from app.modules.ingestion.business_imports import resolve_layout as resolve_layout
from app.modules.ingestion.business_imports import (
    supported_contract_fingerprints as supported_contract_fingerprints,
)
from app.modules.ingestion.business_imports import value_labels as value_labels
from app.modules.ingestion.mapping_engine import resolve as resolve
from app.modules.ingestion.mapping_engine import (
    selected_configuration as selected_configuration,
)
from app.modules.ingestion.reference_lookup import reference_fields as reference_fields
from app.modules.ingestion.reference_lookup import (
    reference_workflow_mismatch as reference_workflow_mismatch,
)
from app.modules.ingestion.reference_lookup import resolve_codes as resolve_codes
from app.modules.ingestion.schemas import UploadFileLayout as UploadFileLayout
from app.modules.ingestion.services.dataset_policy import workflow_target_available
from app.modules.ingestion.services.reference_preview import (
    evaluate_reference_sample as evaluate_reference_sample,
)
from app.modules.ingestion.services.write_requirements import (
    missing_create_values as missing_create_values,
)


def available_workflows(domain: str) -> frozenset[str]:
    return frozenset(
        contract.name
        for contract in CONTRACTS.values()
        if contract.domain == domain and contract.enabled and workflow_target_available(contract)
    )
