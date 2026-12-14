"""Công bố 3 gold mart của Phòng Đào tạo từ dữ liệu nghiệp vụ đã nạp vào app.*.

Worker Gold build mart từ artifact Gold trên MinIO, nên dữ liệu nạp thẳng vào Postgres không tự
xuất hiện ở trang kết quả học phần. Script này build mart bằng chính các hàm build/publish của
pipeline, gắn với đúng các gold_job nguồn đang active của phòng (để worker coi snapshot là
"không đổi" và không ghi đè cho tới khi có lần upload mới).

    python -m data.synthetic.dtu.publish_marts
"""

from __future__ import annotations

import json
import sys
from datetime import UTC, datetime

from sqlalchemy import create_engine, text

from app.modules.pipeline.services import gold_academic_entity_counts as counts_mart
from app.modules.pipeline.services import gold_course_class_performance as class_mart
from app.modules.pipeline.services import gold_course_performance_mart as course_mart
from app.modules.pipeline.services import gold_course_performance_refresh as course_refresh

from .export import env

PDT = 2

RECORD_SQL = {
    "course": "SELECT course_code, course_name FROM app.course",
    "semester": "SELECT semester_code, academic_year FROM app.semester",
    "class": """SELECT c.class_code, co.course_code, s.semester_code FROM app.class c
                JOIN app.course co USING (course_id) JOIN app.semester s USING (semester_id)""",
    "enrollment": """SELECT st.student_code, c.class_code, e.enrollment_status FROM app.enrollment e
                     JOIN app.student st USING (student_id) JOIN app.class c USING (class_id)""",
    "enrollment_grade": """SELECT st.student_code, c.class_code, g.midterm_score, g.final_score,
                                  g.total_score, g.letter_grade
                           FROM app.enrollment_grade g JOIN app.enrollment e USING (enrollment_id)
                           JOIN app.student st USING (student_id) JOIN app.class c USING (class_id)""",
    "class_lecturer": """SELECT c.class_code, e.employee_code, cl.is_primary, cl.teaching_role
                         FROM app.class_lecturer cl JOIN app.class c USING (class_id)
                         JOIN app.employee e ON e.employee_id = cl.lecturer_id""",
    "student": "SELECT student_code FROM app.student",
    "faculty": "SELECT faculty_code FROM app.faculty",
    "major": "SELECT major_code FROM app.major",
    "program": "SELECT program_code FROM app.program",
}


def plain(row) -> dict:
    out = {}
    for k, v in dict(row).items():
        out[k] = float(v) if v is not None and type(v).__name__ == "Decimal" else v
    return out


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    e = env()
    engine = create_engine(
        f"postgresql+psycopg://{e['DB_USER']}:{e['DB_PASSWORD']}@{e.get('DB_HOST', 'localhost')}:"
        f"{e.get('DB_PORT', 5434)}/{e['DB_NAME']}")
    with engine.connect() as conn:
        records = {name: [plain(r) for r in conn.execute(text(sql)).mappings()]
                   for name, sql in RECORD_SQL.items()}
    print({k: len(v) for k, v in records.items()})
    now = datetime.now(UTC)

    with engine.begin() as conn:
        # 1. gold.course_performance
        sources = course_refresh._relevant_sources_by_department(conn).get(PDT, [])
        if not sources:
            print("PDT chưa có nguồn Gold active: bỏ qua các mart.")
            return
        merged = {ent: {} for ent in course_mart.REQUIRED_ENTITIES}
        for ent in merged:
            course_refresh.merge_records(merged[ent], ent, records[ent])
        snapshots = [
            course_mart.GoldMartSourceSnapshot(
                dataset_id=int(s["dataset_id"]), scope=str(s["scope"]), gold_snapshot_id=str(s["job_id"]),
                silver_snapshot_id=str(s["silver_snapshot_id"]), status=str(s["status"]),
                is_active_scope_job=True,
                manifest_ref=json.loads(s["source_manifest_ref"]) if isinstance(s["source_manifest_ref"], str)
                else dict(s["source_manifest_ref"]),
                entities=frozenset(course_mart.REQUIRED_ENTITIES), publication_status=s.get("publication_status"))
            for s in sources
        ]
        build = course_mart.build_course_performance_mart(
            owner_department_id=PDT, sources=snapshots,
            courses=list(merged["course"].values()), semesters=list(merged["semester"].values()),
            classes=list(merged["class"].values()), enrollments=list(merged["enrollment"].values()),
            grades=list(merged["enrollment_grade"].values()))
        sid = course_mart.publish_course_performance_mart_sync(conn, owner_department_id=PDT, build=build)
        print(f"gold.course_performance: {len(build.rows)} dòng, snapshot {sid}")

        # 2. gold.course_class_performance
        sources = class_mart._sources_by_department(conn).get(PDT, [])
        if sources:
            ents = class_mart.REQUIRED_ENTITIES | class_mart.OPTIONAL_ENTITIES
            pairs = [(sources[0], {ent: records[ent] for ent in ents})] + [(s, {}) for s in sources[1:]]
            cbuild = class_mart.build_class_performance(pairs)
            for sql, params in class_mart.publication_statements(owner_department_id=PDT, build=cbuild, now=now):
                conn.execute(text(sql), params)
            print(f"gold.course_class_performance: {len(cbuild.rows)} dòng")

        # 3. gold.academic_entity_counts
        sources = counts_mart._sources_by_department(conn).get(PDT, [])
        if sources:
            ents = counts_mart.ENTITY_KEY_FIELDS.keys()
            pairs = [(sources[0], {ent: records[ent] for ent in ents})] + [(s, {}) for s in sources[1:]]
            nbuild = counts_mart.build_entity_counts(pairs)
            for sql, params in counts_mart.publication_statements(owner_department_id=PDT, build=nbuild, now=now):
                conn.execute(text(sql), params)
            print("gold.academic_entity_counts:", {r.entity: r.distinct_count for r in nbuild.rows})


if __name__ == "__main__":
    main()
