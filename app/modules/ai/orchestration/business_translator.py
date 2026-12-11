"""Centralized Business Terminology Registry, Business Response Translator & Adaptive Presentation Policy.

Chuẩn hóa ngôn ngữ nghiệp vụ tiếng Việt cho toàn bộ 9 roles và mọi intent của UniLake AI,
đảm bảo người dùng nghiệp vụ không nhìn thấy technical identifiers (UUID, scope hash,
dataset_id, tên cột SQL, snapshot ID) trong phần trả lời chính.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Mapping

from pydantic import BaseModel, ConfigDict

from app.core.roles import RoleCode
from app.modules.ai.orchestration.intent_classifier import ChatIntent

# ---------------------------------------------------------------------------
# 1. Centralized Business Terminology Registry
# ---------------------------------------------------------------------------

ENTITY_DISPLAY_NAMES: Mapping[str, str] = {
    "faculty": "Khoa",
    "import_academic_faculty_v2": "Danh mục khoa",
    "program": "Ngành đào tạo",
    "major": "Ngành đào tạo",
    "student": "Sinh viên",
    "course": "Học phần",
    "class": "Lớp học phần",
    "semester": "Học kỳ",
    "enrollment": "Đăng ký học phần",
    "applicant": "Hồ sơ tuyển sinh",
    "admission": "Kết quả tuyển sinh",
    "import_admissions_registration_v1": "Hồ sơ đăng ký tuyển sinh",
    "employee": "Nhân sự",
    "lecturer": "Giảng viên",
    "assignment": "Phân công công tác",
}

DATASET_DISPLAY_NAMES: Mapping[str, str] = {
    "gold.academic_summary": "Dữ liệu tổng hợp đào tạo",
    "gold.course_performance": "Dữ liệu kết quả học phần",
    "gold.academic_entity_counts": "Số lượng thực thể Đào tạo",
    "gold.course_class_performance": "Dữ liệu kết quả theo lớp học phần",
    "gold.admissions_summary": "Dữ liệu tổng hợp tuyển sinh",
    "gold.hr_summary": "Dữ liệu tổng hợp nhân sự",
}

METRIC_DISPLAY_NAMES: Mapping[str, str] = {
    "record_count": "Số lượng bản ghi",
    "total_enrollments": "Tổng lượt đăng ký",
    "graded_count": "Đã có điểm",
    "passed_count": "Đạt",
    "failed_count": "Không đạt",
    "pending_count": "Chưa có điểm",
    "pass_rate": "Tỷ lệ đạt",
    "failure_rate": "Tỷ lệ không đạt",
    "grade_completion_rate": "Tỷ lệ hoàn tất điểm",
}

COLUMN_DISPLAY_NAMES: Mapping[str, str] = {
    "entity": "Đối tượng",
    "metric": "Chỉ số",
    "value": "Giá trị",
    "record_count": "Số lượng bản ghi",
    "published_at": "Ngày công bố",
    "course_code": "Mã học phần",
    "course_name": "Tên học phần",
    "semester_code": "Học kỳ",
    "academic_year": "Năm học",
    "total_enrollments": "Tổng lượt đăng ký",
    "graded_count": "Đã có điểm",
    "passed_count": "Đạt",
    "failed_count": "Không đạt",
    "pending_count": "Chưa có điểm",
    "pass_rate": "Tỷ lệ đạt (%)",
    "failure_rate": "Tỷ lệ không đạt (%)",
    "grade_completion_rate": "Hoàn tất điểm (%)",
}

TECHNICAL_ROLES: frozenset[RoleCode] = frozenset({RoleCode.DATA_ADMIN, RoleCode.ADMIN})


def get_entity_display_name(identifier: str, fallback: str | None = None) -> str:
    key = identifier.strip().lower()
    if key in ENTITY_DISPLAY_NAMES:
        return ENTITY_DISPLAY_NAMES[key]
    return fallback or identifier


def get_dataset_display_name(dataset_key: str) -> str:
    return DATASET_DISPLAY_NAMES.get(dataset_key.strip().lower(), "Dữ liệu đã công bố")


def get_metric_display_name(metric_key: str) -> str:
    return METRIC_DISPLAY_NAMES.get(metric_key.strip().lower(), metric_key)


def format_date_vi(raw_timestamp: str | datetime | None) -> str:
    """Chuyển ISO timestamp sang định dạng ngày DD/MM/YYYY dễ đọc."""
    if raw_timestamp is None:
        return "chưa rõ ngày"
    if isinstance(raw_timestamp, datetime):
        return raw_timestamp.strftime("%d/%m/%Y")
    text = str(raw_timestamp).strip()
    if not text:
        return "chưa rõ ngày"
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        return parsed.strftime("%d/%m/%Y")
    except ValueError:
        return text[:10] if len(text) >= 10 else text


def format_number_vi(value: int | float) -> str:
    if isinstance(value, int) or (isinstance(value, float) and value.is_integer()):
        return f"{int(value):,}".replace(",", ".")
    return f"{value:,.2f}".replace(",", "_").replace(".", ",").replace("_", ".")


# ---------------------------------------------------------------------------
# 2. Adaptive Presentation Policy (Intent-aware + Role-aware)
# ---------------------------------------------------------------------------


class PresentationPolicy(BaseModel):
    """Chỉ dẫn trình bày thích ứng cho Frontend theo intent và role người dùng."""

    model_config = ConfigDict(extra="forbid")

    show_evidence_cards: bool = False
    show_chart: bool = False
    show_table: bool = False
    show_technical_metadata: bool = False
    collapse_sources: bool = True
    # Hiển thị thẻ quyết định (kết luận, căn cứ, phương án, độ tin cậy, bước tiếp theo).
    show_decision_card: bool = False
    # Chi tiết đầy đủ của Decision Engine (WSM/TOPSIS, bằng chứng) chỉ mở khi người dùng bấm xem.
    collapse_decision_details: bool = True


def build_presentation_policy(
    *,
    intent: ChatIntent,
    roles: frozenset[RoleCode] | set[RoleCode],
    has_decision_support: bool = False,
    data_row_count: int = 0,
) -> PresentationPolicy:
    """Xác định chính sách hiển thị theo intent và quyền người dùng.

    - Business roles (Staff, Manager, Viewer): không hiển thị technical metadata ở phần chính.
    - Technical roles (Data Admin, System Admin): cho phép xem technical metadata theo quyền.
    - DESCRIPTIVE_ANALYTICS đơn giản: không lặp lại số liệu ở cả paragraph, KPI cards, chart và table.
    """
    show_technical = bool(set(roles) & TECHNICAL_ROLES)
    intent_val = intent.value if isinstance(intent, ChatIntent) else str(intent)

    if intent_val in ("GENERAL_CONVERSATION", "CLARIFICATION"):
        return PresentationPolicy(
            show_evidence_cards=False,
            show_chart=False,
            show_table=False,
            show_technical_metadata=show_technical,
            collapse_sources=True,
        )

    if intent_val == "DESCRIPTIVE_ANALYTICS":
        return PresentationPolicy(
            show_evidence_cards=data_row_count > 0,
            show_chart=data_row_count >= 2,
            show_table=False,
            show_technical_metadata=show_technical,
            collapse_sources=True,
        )

    if intent_val == "COMPARATIVE_ANALYTICS":
        return PresentationPolicy(
            show_evidence_cards=data_row_count > 0,
            show_chart=data_row_count >= 2,
            show_table=data_row_count >= 2,
            show_technical_metadata=show_technical,
            collapse_sources=True,
        )

    if intent_val in ("DIAGNOSTIC_ANALYTICS", "WHAT_IF_ANALYSIS"):
        return PresentationPolicy(
            show_evidence_cards=data_row_count > 0,
            show_chart=False,
            show_table=False,
            show_technical_metadata=show_technical,
            collapse_sources=True,
        )

    # PRESCRIPTIVE_ANALYTICS / DECISION_SUPPORT
    return PresentationPolicy(
        show_evidence_cards=not has_decision_support and data_row_count > 0,
        show_chart=False,
        show_table=False,
        show_technical_metadata=show_technical,
        collapse_sources=True,
    )


# ---------------------------------------------------------------------------
# 3. Business Response Translator
# ---------------------------------------------------------------------------


def translate_descriptive_count_answer(
    *,
    entity_label: str,
    rows: list[dict[str, Any]],
) -> str:
    """Diễn giải kết quả thống kê số lượng bằng tiếng Việt nghiệp vụ tự nhiên.

    Không hiển thị dataset_id, scope hash, UUID hay tên entity kỹ thuật.
    Không cộng dồn số liệu khi chưa có bằng chứng các nguồn không trùng nhau.
    Không kết luận đợt mới nhất là tổng duy nhất toàn trường khi chưa xác minh.
    """
    if not rows:
        return f"Hiện chưa có dữ liệu về {entity_label} được công bố trong phạm vi quản lý của bạn."

    if all(row.get("distinct") for row in rows):
        # Số đã khử trùng theo mã nghiệp vụ trên mọi file đã công bố của phòng.
        if len(rows) == 1:
            row = rows[0]
            uploads = int(row.get("source_upload_count") or 0)
            return (
                f"Hiện có **{format_number_vi(int(row.get('record_count', 0)))} {entity_label}** "
                f"trong phạm vi quản lý của bạn (cập nhật ngày "
                f"{format_date_vi(row.get('published_at'))}; đếm theo mã không trùng trên "
                f"{format_number_vi(uploads)} file đã công bố)."
            )
        lines = [
            f"- Đơn vị {i}: **{format_number_vi(int(row.get('record_count', 0)))} {entity_label}**"
            for i, row in enumerate(rows, start=1)
        ]
        return (
            f"Số {entity_label} theo từng đơn vị quản lý dữ liệu (đếm theo mã không trùng):\n"
            + "\n".join(lines)
        )

    sorted_rows = sorted(
        rows,
        key=lambda r: str(r.get("published_at") or ""),
        reverse=True,
    )

    if len(sorted_rows) == 1:
        row = sorted_rows[0]
        count_str = format_number_vi(int(row.get("record_count", 0)))
        date_str = format_date_vi(row.get("published_at"))
        return (
            f"Dữ liệu đã công bố (cập nhật ngày {date_str}) hiện ghi nhận "
            f"**{count_str} bản ghi {entity_label}** trong phạm vi quản lý của bạn."
        )

    lines = []
    for row in sorted_rows:
        count_str = format_number_vi(int(row.get("record_count", 0)))
        date_str = format_date_vi(row.get("published_at"))
        lines.append(f"- Đợt cập nhật ngày {date_str}: **{count_str} bản ghi**")

    return (
        f"Dữ liệu đã công bố hiện ghi nhận số lượng bản ghi **{entity_label}** "
        f"theo {len(sorted_rows)} đợt cập nhật gần nhất:\n"
        + "\n".join(lines)
        + "\n\n*Lưu ý:* Các đợt dữ liệu trên chưa được gộp trùng tự động nên không cộng dồn "
        f"trực tiếp thành tổng số {entity_label} duy nhất toàn trường; đồng thời đợt mới nhất "
        "chưa được xác minh là danh mục đầy đủ thay thế toàn bộ các đợt trước."
    )


def build_descriptive_insights(
    *,
    entity_label: str,
    rows: list[dict[str, Any]],
) -> tuple[list[str], list[dict[str, Any]]]:
    """Tạo nhận định vấn đề và khuyến nghị giải pháp có căn cứ từ dữ liệu thống kê."""
    if not rows:
        return (
            [f"Chưa có dữ liệu {entity_label} được công bố trong phạm vi quản lý."],
            [
                {
                    "title": f"Kiểm tra và công bố dữ liệu {entity_label}",
                    "summary": f"Chưa ghi nhận dữ liệu {entity_label} hợp lệ để phục vụ thống kê và ra quyết định.",
                    "recommended_actions": [
                        f"Kiểm tra tiến độ nhập liệu và làm sạch bộ dữ liệu {entity_label}.",
                        "Xác nhận hoàn tất quy trình công bố dữ liệu trước khi tổng hợp báo cáo.",
                    ],
                }
            ],
        )

    sorted_rows = sorted(
        rows,
        key=lambda r: str(r.get("published_at") or ""),
        reverse=True,
    )
    if len(sorted_rows) == 1:
        date_str = format_date_vi(sorted_rows[0].get("published_at"))
        return (
            [],
            [
                {
                    "title": f"Duy trì cập nhật định kỳ danh mục {entity_label}",
                    "summary": f"Dữ liệu hiện đồng bộ trên 1 đợt công bố ({date_str}), có thể sử dụng làm cơ sở theo dõi.",
                    "recommended_actions": [
                        f"Đối chiếu định kỳ danh mục {entity_label} khi có thay đổi cơ cấu tổ chức.",
                    ],
                }
            ],
        )

    counts = [int(r.get("record_count", 0)) for r in sorted_rows]
    dates = [format_date_vi(r.get("published_at")) for r in sorted_rows]
    min_c, max_c = min(counts), max(counts)
    findings = [
        f"Dữ liệu {entity_label} hiện phân tán trên {len(sorted_rows)} đợt cập nhật "
        f"({', '.join(dates)}) với số lượng dao động từ {format_number_vi(min_c)} đến {format_number_vi(max_c)} bản ghi mỗi đợt.",
        f"Các đợt cập nhật chưa được gộp trùng tự động nên chưa thể xác định một con số tổng {entity_label} duy nhất toàn đơn vị.",
    ]
    recommendations = [
        {
            "title": f"Chuẩn hóa và hợp nhất danh mục {entity_label} theo kỳ công bố",
            "summary": (
                f"Cần rà soát sự chênh lệch số lượng bản ghi {entity_label} giữa đợt mới nhất ({dates[0]}) "
                "và các đợt trước đó để chốt một bộ danh mục chuẩn duy nhất."
            ),
            "recommended_actions": [
                f"Đối chiếu danh sách {entity_label} giữa đợt {dates[0]} và các đợt trước để xác định bản ghi trùng hoặc thiếu.",
                f"Phối hợp bộ phận quản trị dữ liệu thiết lập quy tắc hợp nhất {entity_label} theo mã định danh duy nhất.",
                "Chỉ sử dụng bộ danh mục đã hợp nhất cho báo cáo tổng hợp cấp lãnh đạo.",
            ],
        }
    ]
    return findings, recommendations
