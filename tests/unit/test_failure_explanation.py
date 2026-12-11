from app.modules.ingestion.services.failure_explanation import RECOVERED_ACTION, explain_failure
from app.modules.pipeline.services.silver_worker import failure_detail


def test_unknown_system_failure_names_stage_and_says_reupload_when_recovered():
    result = explain_failure(
        "AUTO_PIPELINE_PROCESSING_FAILED", "profile", similar_failures=4, recovered=True
    )
    assert result["stage_label"] == "dựng cấu hình đọc tệp"
    assert result["system_fault"] is True
    assert result["action"] == RECOVERED_ACTION
    assert result["similar_failures"] == 4


def test_data_problem_is_not_blamed_on_system_even_if_recovered():
    result = explain_failure(
        "AUTO_PIPELINE_DATA_OR_CONFIGURATION_INVALID", "cleaning", recovered=True
    )
    assert result["system_fault"] is False
    assert result["action"].startswith("Kiểm tra lại tệp")


def test_transient_failure_without_recovery_asks_to_wait():
    result = explain_failure("AUTO_PIPELINE_INFRASTRUCTURE_TRANSIENT", None)
    assert result["stage_label"] is None
    assert result["action"] == "Đợi vài phút rồi nạp lại tệp."


def test_failure_detail_keeps_stage_and_short_message():
    detail = failure_detail("cleaning", KeyError("x" * 900))
    assert detail["stage"] == "cleaning"
    assert detail["exception"] == "KeyError"
    assert len(detail["message"]) == 500
