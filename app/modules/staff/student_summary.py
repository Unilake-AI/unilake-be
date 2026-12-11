"""Tóm tắt cho trang "Sinh viên" của nhân viên Đào tạo.

Trang trả lời hai câu hỏi: "Tìm sinh viên" và "Hồ sơ sinh viên đã đủ chưa". Phần tóm tắt cho:
- các ô chỉ số (tổng, đang học, chưa xếp lớp sinh hoạt, số khoa/ngành/khóa có sinh viên);
- số sinh viên của từng lựa chọn lọc (khoa, ngành, khóa, lớp sinh hoạt, trạng thái), để bộ lọc chỉ
  đưa ra lựa chọn có dữ liệu và cây tổ chức đếm sinh viên chứ không đếm ngành;
- cảnh báo hồ sơ thiếu, viết bằng lời thường kèm việc cần làm.

Số đếm dùng cùng truy vấn với danh sách sinh viên (/staff/business/academic/students) nên khớp với
bảng. Hàm build_summary là hàm thuần để dễ kiểm thử; phần đọc dữ liệu ở staff_student_summary_repo.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

ACTIVE_STATUSES = frozenset({"ACTIVE", "STUDYING"})  # so sánh không phân biệt hoa thường


class Facet(BaseModel):
    value: str
    label: str
    count: int
    parent: str | None = None  # ngành → mã khoa; lớp sinh hoạt → mã ngành


class StudentGap(BaseModel):
    key: str  # dùng làm bộ lọc nhanh, ví dụ "no_cohort"
    text: str
    action: str
    count: int


class StudentSummary(BaseModel):
    total: int
    active: int
    without_cohort: int
    faculties: list[Facet] = Field(default_factory=list)
    majors: list[Facet] = Field(default_factory=list)
    years: list[Facet] = Field(default_factory=list)
    cohorts: list[Facet] = Field(default_factory=list)
    statuses: list[Facet] = Field(default_factory=list)
    gaps: list[StudentGap] = Field(default_factory=list)
    students_dataset_id: int | None = None  # để nút "Nạp lại bộ Sinh viên" chọn sẵn bộ này


def _facets(
    rows: Iterable[Mapping[str, object]], value: str, label: str, parent: str | None = None
) -> list[Facet]:
    """Gom số sinh viên theo một cột; bỏ giá trị rỗng; đông nhất trước rồi theo tên."""
    counts: dict[str, Facet] = {}
    for r in rows:
        key = r.get(value)
        if key in (None, ""):
            continue
        key = str(key)
        f = counts.get(key)
        if f is None:
            f = counts[key] = Facet(
                value=key,
                label=str(r.get(label) or key),
                count=0,
                parent=str(r[parent]) if parent and r.get(parent) else None,
            )
        f.count += int(r.get("n") or 0)  # type: ignore[call-overload]
    return sorted(counts.values(), key=lambda f: (-f.count, f.label))


def _disambiguate(facets: list[Facet]) -> list[Facet]:
    """Hai ngành trùng tên ("Kế toán") thì thêm mã để phân biệt."""
    seen: dict[str, int] = {}
    for f in facets:
        seen[f.label] = seen.get(f.label, 0) + 1
    for f in facets:
        if seen[f.label] > 1:
            f.label = f"{f.label} ({f.value})"
    return facets


def build_summary(
    rows: Iterable[Mapping[str, object]], students_dataset_id: int | None = None
) -> StudentSummary:
    """`rows`: số sinh viên (cột `n`) theo từng tổ hợp khoa/ngành/khóa/lớp/trạng thái."""
    rows = list(rows)
    total = sum(int(r.get("n") or 0) for r in rows)  # type: ignore[call-overload]
    active = sum(
        int(r.get("n") or 0)  # type: ignore[call-overload]
        for r in rows
        if str(r.get("student_status") or "").upper() in ACTIVE_STATUSES
    )
    without_cohort = sum(
        int(r.get("n") or 0)  # type: ignore[call-overload]
        for r in rows
        if not r.get("cohort_code")
    )
    gaps = []
    if total and without_cohort:
        gaps.append(
            StudentGap(
                key="no_cohort",
                text=(
                    f"{without_cohort}/{total} sinh viên chưa xếp lớp sinh hoạt; ảnh hưởng tới "
                    "thống kê theo lớp và theo dõi cố vấn học tập."
                ),
                action="Bổ sung cột Lớp sinh hoạt trong tệp Sinh viên rồi nạp lại.",
                count=without_cohort,
            )
        )
    return StudentSummary(
        total=total,
        active=active,
        without_cohort=without_cohort,
        faculties=_facets(rows, "faculty_code", "faculty_name"),
        majors=_disambiguate(_facets(rows, "major_code", "major_name", "faculty_code")),
        years=_facets(rows, "year_label", "year_label"),
        cohorts=_facets(rows, "cohort_code", "cohort_name", "major_code"),
        statuses=_facets(rows, "student_status", "student_status"),
        gaps=gaps,
        students_dataset_id=students_dataset_id,
    )
