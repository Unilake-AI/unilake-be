"""Tóm tắt cho hai trang của nhân viên Đào tạo: "Kết quả học tập" và "Chương trình đào tạo".

Cả hai trả lời câu hỏi của người nhập liệu: dữ liệu đã đủ chưa, có gì bất thường, phải làm gì.

Kết quả học tập (build_grade_summary)
- Mỗi học phần và mỗi lớp: số lượt đăng ký, số đã có điểm tổng kết, số thiếu điểm giữa kỳ/cuối kỳ,
  số không đạt, điểm trung bình và số sinh viên theo từng mức điểm chữ A/B/C/D/F.
- "Đạt" = điểm tổng kết từ 4 trở lên (thang 10), tương ứng điểm chữ D trở lên.
- Điểm chữ được gộp về A/B/C/D/F theo ký tự đầu (B+ → B). Nếu thiếu điểm chữ mà có điểm tổng kết
  thì suy ra theo thang 10: A ≥ 8,5; B ≥ 7; C ≥ 5,5; D ≥ 4; còn lại F.
- Cảnh báo: lượt đăng ký chưa có điểm, thiếu điểm thành phần, và toàn bộ điểm cùng một mức
  (thường là tệp mẫu hoặc nhập sai cột).

Chương trình đào tạo (build_curriculum_summary)
- Mỗi chương trình: số khung, số học phần trong khung, tổng tín chỉ, số sinh viên đang theo.
- Học phần trong danh mục chưa thuộc khung nào.
- Lượt đăng ký học phần không có trong khung của chương trình sinh viên theo học; chỉ tính được
  với chương trình đã có học phần trong khung (None nếu chưa chương trình nào có).

Các hàm build_* là hàm thuần để dễ kiểm thử; phần đọc dữ liệu ở staff_academic_summary_repo.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING

from pydantic import BaseModel, Field

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

LETTERS = ("A", "B", "C", "D", "F")
PASS_SCORE = 4.0
UNIFORM_MIN = 20  # chỉ cảnh báo "toàn bộ cùng một mức" khi đủ nhiều điểm


class Gap(BaseModel):
    key: str
    text: str
    action: str
    count: int


# ---------------------------------------------------------------- Kết quả học tập


class GradeStats(BaseModel):
    enrolled: int = 0
    graded: int = 0  # đã có điểm tổng kết
    missing_midterm: int = 0
    missing_final: int = 0
    failing: int = 0
    average: float | None = None
    letters: dict[str, int] = Field(default_factory=lambda: dict.fromkeys(LETTERS, 0))


class ClassGrades(GradeStats):
    class_id: int | None = None
    class_code: str
    semester_code: str | None = None


class CourseGrades(GradeStats):
    course_code: str
    course_name: str
    classes: list[ClassGrades] = Field(default_factory=list)


class GradeSummary(BaseModel):
    semester_code: str | None
    semesters: list[str]
    totals: GradeStats
    courses: list[CourseGrades]
    gaps: list[Gap]
    grades_dataset_id: int | None


def letter_of(letter: str | None, total: float | None) -> str | None:
    head = (letter or "").strip()[:1].upper()
    if head in LETTERS:
        return head
    if total is None:
        return None
    if total >= 8.5:
        return "A"
    if total >= 7:
        return "B"
    if total >= 5.5:
        return "C"
    if total >= PASS_SCORE:
        return "D"
    return "F"


class _Acc:
    def __init__(self) -> None:
        self.stats = GradeStats()
        self.score_sum = 0.0

    def add_grade(self, row: Mapping, n: int) -> None:
        s = self.stats
        total = None if row.get("total_score") is None else float(row["total_score"])
        if row.get("midterm_score") is None:
            s.missing_midterm += n
        if row.get("final_score") is None:
            s.missing_final += n
        if total is None:
            return
        s.graded += n
        self.score_sum += total * n
        if total < PASS_SCORE:
            s.failing += n
        letter = letter_of(row.get("letter_grade"), total)
        if letter:
            s.letters[letter] += n

    def done(self) -> GradeStats:
        if self.stats.graded:
            self.stats.average = round(self.score_sum / self.stats.graded, 2)
        return self.stats


def build_grade_summary(
    enrollments: Iterable[Mapping],
    grades: Iterable[Mapping],
    *,
    semester_code: str | None,
    semesters: list[str],
    grades_dataset_id: int | None,
) -> GradeSummary:
    """enrollments: (class_id, class_code, course_code, course_name, semester_code, n).
    grades: (class_code, midterm_score, final_score, total_score, letter_grade, n) — đã gom nhóm."""
    names: dict[str, str] = {}
    class_info: dict[str, dict] = {}
    totals, by_course, by_class = _Acc(), defaultdict(_Acc), defaultdict(_Acc)
    for row in enrollments:
        code, course, n = row["class_code"], row["course_code"], int(row["n"])
        names[course] = row.get("course_name") or course
        info = class_info.setdefault(
            code,
            {"course": course, "class_id": row.get("class_id"), "semester": row["semester_code"]},
        )
        info["course"] = course
        for acc in (totals, by_course[course], by_class[code]):
            acc.stats.enrolled += n
    for row in grades:
        code, n = row["class_code"], int(row["n"])
        info = class_info.get(code)
        if info is None:  # điểm của lớp không còn lượt đăng ký nào: vẫn tính vào tổng
            totals.add_grade(row, n)
            continue
        for acc in (totals, by_course[info["course"]], by_class[code]):
            acc.add_grade(row, n)

    courses: list[CourseGrades] = []
    for course, acc in by_course.items():
        classes = [
            ClassGrades(
                class_code=code,
                class_id=info["class_id"],
                semester_code=info["semester"],
                **by_class[code].done().model_dump(),
            )
            for code, info in sorted(class_info.items())
            if info["course"] == course
        ]
        courses.append(
            CourseGrades(
                course_code=course,
                course_name=names[course],
                classes=classes,
                **acc.done().model_dump(),
            )
        )
    courses.sort(key=lambda c: c.course_code)
    stats = totals.done()
    return GradeSummary(
        semester_code=semester_code,
        semesters=semesters,
        totals=stats,
        courses=courses,
        gaps=_grade_gaps(stats),
        grades_dataset_id=grades_dataset_id,
    )


def _grade_gaps(s: GradeStats) -> list[Gap]:
    gaps: list[Gap] = []
    missing = max(0, s.enrolled - s.graded)
    if missing:
        gaps.append(
            Gap(
                key="missing_total",
                text=f"{missing}/{s.enrolled} lượt đăng ký chưa có điểm tổng kết.",
                action="Nạp bổ sung tệp Kết quả học tập cho các lớp còn thiếu.",
                count=missing,
            )
        )
    parts = max(s.missing_midterm, s.missing_final)
    if parts:
        gaps.append(
            Gap(
                key="missing_parts",
                text=(
                    f"{s.missing_midterm} bản ghi thiếu điểm giữa kỳ, "
                    f"{s.missing_final} bản ghi thiếu điểm cuối kỳ."
                ),
                action="Kiểm tra cột điểm giữa kỳ/cuối kỳ trong tệp điểm rồi nạp lại.",
                count=parts,
            )
        )
    used = [letter for letter, n in s.letters.items() if n]
    if s.graded >= UNIFORM_MIN and len(used) == 1:
        gaps.append(
            Gap(
                key="uniform",
                text=(
                    f"Toàn bộ {s.graded} điểm đều là {used[0]}"
                    f"{f' (trung bình {s.average:g})' if s.average is not None else ''}; "
                    "phân bố này bất thường."
                ),
                action="Kiểm tra lại tệp điểm: có thể là dữ liệu mẫu hoặc nhập nhầm cột.",
                count=s.graded,
            )
        )
    return gaps


# ---------------------------------------------------------------- Chương trình đào tạo


class ProgramCurriculum(BaseModel):
    program_code: str
    program_name: str
    faculty_code: str | None
    faculty_name: str | None
    curricula: int
    courses: int
    credits: int
    students: int


class CoursePlacement(BaseModel):
    program_code: str
    semester_no: int | None  # học kỳ dự kiến trong khung


class CourseInCurricula(BaseModel):
    """Học phần và các chương trình có nó trong khung: trả lời "học phần X nằm ở đâu"."""

    course_code: str
    course_name: str
    credits: int
    placements: list[CoursePlacement]


class CurriculumSummary(BaseModel):
    programs: list[ProgramCurriculum]
    courses: list[CourseInCurricula] = Field(default_factory=list)
    faculties: int
    curricula: int
    programs_with_courses: int
    catalog_courses: int
    unused_courses: int  # học phần trong danh mục chưa thuộc khung nào
    outside_enrollments: int | None  # đăng ký ngoài khung; None = chưa kiểm tra được
    gaps: list[Gap]
    curriculum_dataset_id: int | None


def build_curriculum_summary(
    programs: Iterable[Mapping],
    curricula: Iterable[Mapping],
    curriculum_courses: Iterable[Mapping],
    courses: Iterable[Mapping],
    students: Iterable[Mapping],
    enrollments: Iterable[Mapping],
    *,
    curriculum_dataset_id: int | None,
) -> CurriculumSummary:
    """programs: (program_code, program_name, faculty_code, faculty_name);
    curricula: (curriculum_id, program_code); curriculum_courses: (curriculum_id, course_code);
    courses: (course_code, credit_hours); students: (program_code, n);
    enrollments: (program_code, course_code, n)."""
    credits = {c["course_code"]: int(c.get("credit_hours") or 0) for c in courses}
    program_of = {c["curriculum_id"]: c["program_code"] for c in curricula}
    curricula_count: dict[str, int] = defaultdict(int)
    for program in program_of.values():
        curricula_count[program] += 1
    in_program: dict[str, set[str]] = defaultdict(set)
    used: set[str] = set()
    placed: dict[str, dict[str, int | None]] = defaultdict(dict)
    for row in curriculum_courses:
        program = program_of.get(row["curriculum_id"])
        if program:
            in_program[program].add(row["course_code"])
            semester = row.get("semester_no")
            placed[row["course_code"]].setdefault(
                program, int(semester) if semester is not None else None
            )
        used.add(row["course_code"])
    student_count = {r["program_code"]: int(r["n"]) for r in students}

    items = [
        ProgramCurriculum(
            program_code=p["program_code"],
            program_name=p.get("program_name") or p["program_code"],
            faculty_code=p.get("faculty_code"),
            faculty_name=p.get("faculty_name"),
            curricula=curricula_count.get(p["program_code"], 0),
            courses=len(in_program.get(p["program_code"], ())),
            credits=sum(credits.get(c, 0) for c in in_program.get(p["program_code"], ())),
            students=student_count.get(p["program_code"], 0),
        )
        for p in programs
    ]
    items.sort(key=lambda p: (p.faculty_name or "", p.program_code))
    with_courses = sum(1 for p in items if p.courses)

    outside: int | None = None
    if in_program:
        outside = sum(
            int(r["n"])
            for r in enrollments
            if r["program_code"] in in_program
            and r["course_code"] not in in_program[r["program_code"]]
        )
    unused = sum(1 for code in credits if code not in used)

    gaps: list[Gap] = []
    empty = len(items) - with_courses
    if empty:
        gaps.append(
            Gap(
                key="empty_curricula",
                text=(
                    f"{empty}/{len(items)} chương trình chưa có học phần nào trong khung; "
                    "chưa kiểm tra được sinh viên đăng ký đúng khung."
                ),
                action="Nạp tệp Khung chương trình (danh sách học phần của từng khung).",
                count=empty,
            )
        )
    if outside:
        gaps.append(
            Gap(
                key="outside_enrollments",
                text=f"{outside} lượt đăng ký học phần không có trong khung chương trình của sinh viên.",
                action="Đối chiếu với khung: học phần tự chọn ngoài khung hay đăng ký nhầm.",
                count=outside,
            )
        )
    course_list = [
        CourseInCurricula(
            course_code=c["course_code"],
            course_name=c.get("course_name") or c["course_code"],
            credits=credits.get(c["course_code"], 0),
            placements=[
                CoursePlacement(program_code=program, semester_no=semester)
                for program, semester in sorted(placed.get(c["course_code"], {}).items())
            ],
        )
        for c in sorted(courses, key=lambda c: c["course_code"])
    ]
    return CurriculumSummary(
        programs=items,
        courses=course_list,
        faculties=len({p.faculty_code for p in items if p.faculty_code}),
        curricula=len(program_of),
        programs_with_courses=with_courses,
        catalog_courses=len(credits),
        unused_courses=unused,
        outside_enrollments=outside,
        gaps=gaps,
        curriculum_dataset_id=curriculum_dataset_id,
    )
