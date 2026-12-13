# ruff: noqa: B007, E731, N806, RUF005
"""Xuất CSV upload theo hợp đồng import và nạp thẳng bộ dữ liệu vào Postgres."""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import time
from collections import defaultdict
from datetime import date, datetime
from pathlib import Path

from .generate import OUT, ROOT, canonical, db

# ----------------------------------------------------------------------------- CSV
YES = {True: "Có", False: "Không", None: ""}


def fmt(v):
    if v is None:
        return ""
    if isinstance(v, bool):
        return YES[v]
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(v, date):
        return v.isoformat()
    if isinstance(v, float):
        return f"{v:g}"
    return str(v)


def write(path: Path, header: list[str], rows) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(header)
        for r in rows:
            w.writerow([fmt(v) for v in r])
            n += 1
    return n


def export_csv(ctx) -> dict[str, int]:
    R = db.rows
    by = lambda t, k: {r[k]: r for r in R[t]}
    emp = by("employee", "employee_id")
    lect = by("lecturer", "employee_id")
    pos = by("position", "position_id")
    qual = by("qualification", "qualification_id")
    fac = by("faculty", "faculty_id")
    maj = by("major", "major_id")
    prog = by("program", "program_id")
    course = by("course", "course_id")
    sem = by("semester", "semester_id")
    cur = by("curriculum", "curriculum_id")
    coh = by("cohort_class", "cohort_class_id")
    stu = by("student", "student_id")
    cls = by("class", "class_id")
    enr = by("enrollment", "enrollment_id")
    year = by("admission_year", "admission_year_id")
    meth = by("admission_method", "admission_method_id")
    appl = by("applicant", "applicant_id")
    dept = {1: "PTS", 2: "PDT", 3: "PNS"}
    ts_code = {}
    for ds, entity, sk, target in db.identities:
        if entity == "applicant":
            ts_code[target["applicant_id"]] = json.loads(sk)[0]
    deg_vi = {"TS": "Tiến sĩ", "ThS": "Thạc sĩ", "KS": "Kỹ sư", "CN": "Cử nhân"}
    out = {}
    hr, pdt, pts = OUT / "01-phong-nhan-su", OUT / "02-phong-dao-tao", OUT / "03-phong-tuyen-sinh"

    out["hr/position"] = write(hr / "00-01-danh-muc-chuc-vu.csv", ["Mã chức vụ", "Tên chức vụ", "Cấp chức vụ"],
                               ((r["position_code"], r["position_name"], r["position_level"]) for r in R["position"]))
    out["hr/qualification"] = write(hr / "00-02-danh-muc-van-bang-chung-chi.csv", ["Tên văn bằng", "Loại văn bằng"],
                                    ((r["qualification_name"], r["qualification_type"]) for r in R["qualification"]))
    out["hr/employee"] = write(
        hr / "01-nhan-vien.csv",
        ["Mã NV", "Họ Và Tên", "Ngày sinh", "Giới tính", "Email", "Số điện thoại", "Ngày vào làm",
         "Trạng thái nhân viên", "Là giảng viên", "Học vị", "Học hàm", "Lĩnh vực nghiên cứu"],
        ((e["employee_code"], e["full_name"], e["date_of_birth"], e["gender"], e["email"], e["phone"],
          e["hire_date"], e["employee_status"], e["employee_id"] in lect,
          deg_vi.get((lect.get(e["employee_id"]) or {}).get("academic_degree"), ""),
          {"GS": "Giáo sư", "PGS": "Phó Giáo sư"}.get((lect.get(e["employee_id"]) or {}).get("academic_title"), ""),
          (lect.get(e["employee_id"]) or {}).get("research_field")) for e in R["employee"]))
    out["hr/assignment"] = write(
        hr / "02-phan-cong.csv",
        ["Mã phân công", "Mã NV", "Mã phòng", "Mã chức vụ", "Ngày bắt đầu", "Ngày kết thúc",
         "Là phân công chính", "Trạng thái phân công"],
        ((f"PC{a['assignment_id']:06d}", emp[a["employee_id"]]["employee_code"], dept[a["department_id"]],
          pos[a["position_id"]]["position_code"], a["start_date"], a["end_date"], a["is_primary"],
          a["assignment_status"]) for a in R["assignment"]))
    out["hr/employee_qualification"] = write(
        hr / "03-bang-cap.csv", ["Mã NV", "Tên bằng cấp", "Loại bằng cấp", "Cơ sở cấp", "Năm cấp"],
        ((emp[q["employee_id"]]["employee_code"], qual[q["qualification_id"]]["qualification_name"],
          qual[q["qualification_id"]]["qualification_type"], q["institution"], q["year_obtained"])
         for q in R["employee_qualification"]))

    out["pdt/faculty"] = write(pdt / "01-danh-muc-khoa.csv", ["Mã khoa", "Tên khoa", "Trạng thái"],
                               ((r["faculty_code"], r["faculty_name"], r["status"]) for r in R["faculty"]))
    out["pdt/major"] = write(pdt / "02-nganh-dao-tao.csv", ["Mã ngành", "Tên ngành", "Mã khoa", "Trạng thái ngành"],
                             ((r["major_code"], r["major_name"], fac[r["faculty_id"]]["faculty_code"], r["status"])
                              for r in R["major"]))
    out["pdt/program"] = write(
        pdt / "03-chuong-trinh-dao-tao.csv",
        ["Mã chương trình", "Tên chương trình", "Mã ngành", "Trình độ", "Thời gian (năm)", "Học phí mỗi tín chỉ", "Trạng thái"],
        ((r["program_code"], r["program_name"], maj[r["major_id"]]["major_code"], r["degree_level"],
          r["duration_years"], r["tuition_fee_per_credit"], r["status"]) for r in R["program"]))
    out["pdt/course"] = write(pdt / "04-hoc-phan.csv", ["Mã học phần", "Tên học phần", "Số tín chỉ", "Trạng thái"],
                              ((r["course_code"], r["course_name"], r["credit_hours"], r["status"]) for r in R["course"]))
    out["pdt/semester"] = write(
        pdt / "05-hoc-ky.csv", ["Mã học kỳ", "Tên học kỳ", "Năm học", "Ngày bắt đầu", "Ngày kết thúc", "Trạng thái"],
        ((s["code"], s["name"], f"{s['ay']}-{s['ay'] + 1}", s["start"], s["end"], sem[s["id"]]["status"])
         for s in ctx["sems"]))
    out["pdt/curriculum"] = write(
        pdt / "06-khung-chuong-trinh.csv",
        ["Mã chương trình", "Phiên bản", "Mã khung", "Tên khung", "Hiệu lực từ", "Hiệu lực đến", "Trạng thái khung",
         "Mã học phần", "Học kỳ", "Loại học phần", "Bắt buộc", "Mã học phần tiên quyết"],
        ((prog[cur[cc["curriculum_id"]]["program_id"]]["program_code"], cur[cc["curriculum_id"]]["version"],
          cur[cc["curriculum_id"]]["curriculum_code"], cur[cc["curriculum_id"]]["curriculum_name"],
          cur[cc["curriculum_id"]]["effective_from"], cur[cc["curriculum_id"]]["effective_to"],
          cur[cc["curriculum_id"]]["status"], course[cc["course_id"]]["course_code"], cc["semester_no"],
          cc["course_type"], cc["is_required"],
          course[cc["prerequisite_course_id"]]["course_code"] if cc["prerequisite_course_id"] else None)
         for cc in R["curriculum_course"]))
    out["pdt/cohort_class"] = write(
        pdt / "07-lop-sinh-hoat.csv",
        ["Mã lớp sinh hoạt", "Tên lớp sinh hoạt", "Mã chương trình", "Năm tuyển sinh", "Mã cố vấn học tập", "Trạng thái"],
        ((c["cohort_code"], c["cohort_name"], prog[c["program_id"]]["program_code"],
          year[c["admission_year_id"]]["year_label"],
          emp[c["advisor_lecturer_id"]]["employee_code"] if c["advisor_lecturer_id"] else None, c["status"])
         for c in R["cohort_class"]))
    out["pdt/student"] = write(
        pdt / "08-ho-so-sinh-vien.csv",
        ["Mã sinh viên", "Họ Và Tên", "Ngày sinh", "Giới tính", "Mã chương trình", "Năm nhập học",
         "Mã lớp sinh hoạt", "Trạng thái sinh viên"],
        ((s["student_code"], s["full_name"], s["date_of_birth"], s["gender"], prog[s["program_id"]]["program_code"],
          year[s["admission_year_id"]]["year_label"], coh[s["cohort_class_id"]]["cohort_code"], s["student_status"])
         for s in R["student"]))
    out["pdt/class"] = write(
        pdt / "09-lop-hoc-phan.csv",
        ["Mã lớp học phần", "Mã học phần", "Mã học kỳ", "Sĩ số tối đa", "Phòng học", "Trạng thái lớp học phần"],
        ((c["class_code"], course[c["course_id"]]["course_code"], sem[c["semester_id"]]["semester_code"],
          c["max_capacity"], c["room"], c["class_status"]) for c in R["class"]))
    out["pdt/class_lecturer"] = write(
        pdt / "10-phan-cong-giang-day.csv",
        ["Mã lớp học phần", "Mã NV", "Vai trò giảng dạy", "Giảng viên chính", "Từ ngày", "Đến ngày"],
        ((cls[c["class_id"]]["class_code"], emp[c["lecturer_id"]]["employee_code"], c["teaching_role"],
          c["is_primary"], c["assigned_from"], c["assigned_to"]) for c in R["class_lecturer"]))
    # Đăng ký & điểm: tách theo học kỳ (mỗi file < 50 MB giới hạn upload)
    enr_by_sem, grade_by_sem = defaultdict(list), defaultdict(list)
    for e in R["enrollment"]:
        c = cls[e["class_id"]]
        enr_by_sem[sem[c["semester_id"]]["semester_code"]].append(
            (stu[e["student_id"]]["student_code"], c["class_code"], e["enrollment_date"], e["enrollment_status"]))
    for g in R["enrollment_grade"]:
        e = enr[g["enrollment_id"]]
        c = cls[e["class_id"]]
        grade_by_sem[sem[c["semester_id"]]["semester_code"]].append(
            (stu[e["student_id"]]["student_code"], c["class_code"], g["registration_date"], g["midterm_score"],
             g["final_score"], g["total_score"], g["grade_value"], g["letter_grade"]))
    out["pdt/enrollment"] = sum(
        write(pdt / "11-dang-ky-hoc-phan" / f"{code}.csv",
              ["Mã sinh viên", "Mã lớp học phần", "Ngày đăng ký học phần", "Trạng thái đăng ký học phần"], rows)
        for code, rows in enr_by_sem.items())
    out["pdt/enrollment_grade"] = sum(
        write(pdt / "12-bang-diem-hoc-phan" / f"{code}.csv",
              ["Mã sinh viên", "Mã lớp học phần", "Ngày đăng ký học phần", "Điểm giữa kỳ", "Điểm cuối kỳ",
               "Điểm tổng kết", "Điểm hệ 4", "Điểm chữ"], rows)
        for code, rows in grade_by_sem.items())

    out["pts/year"] = write(pts / "00-01-danh-muc-nam-tuyen-sinh.csv",
                            ["Năm tuyển sinh", "Ngày bắt đầu", "Ngày kết thúc", "Trạng thái năm tuyển sinh"],
                            ((y["year_label"], y["start_date"], y["end_date"], y["status"]) for y in R["admission_year"]))
    out["pts/method"] = write(pts / "00-02-danh-muc-phuong-thuc-xet-tuyen.csv",
                              ["Mã phương thức", "Tên phương thức", "Điểm tối đa", "Mô tả", "Đang áp dụng"],
                              ((m["method_code"], m["method_name"], m["max_score"], m["description"], m["is_active"])
                               for m in R["admission_method"]))
    reg, res, conf = defaultdict(list), defaultdict(list), defaultdict(list)
    for a in R["admission"]:
        ap = appl[a["applicant_id"]]
        y = year[a["admission_year_id"]]["year_label"]
        key = (ts_code[a["applicant_id"]], prog[a["program_id"]]["program_code"], y,
               meth[a["admission_method_id"]]["method_code"])
        reg[y].append((*key, ap["full_name"], ap["date_of_birth"], ap["gender"], ap["email"], ap["phone"],
                       ap["national_id"], ap["high_school_name"], ap["province"], a["preference_rank"],
                       a["application_date"], "APPLIED"))
        if a["admission_status"] != "APPLIED":
            res[y].append((*key, 1, a["admission_score"], a["admission_status"]))
        if a["enrollment_status"]:
            conf[y].append((*key, 2, a["enrollment_status"], a["enrollment_date"]))
    reg_h = ["Mã thí sinh", "Mã chương trình", "Năm tuyển sinh", "Mã phương thức", "Họ Và Tên", "Ngày sinh",
             "Giới tính", "Email", "Số điện thoại", "CCCD", "Trường THPT", "Tỉnh thành", "Nguyện vọng",
             "Ngày đăng ký", "Trạng thái đăng ký"]
    key_h = ["Mã thí sinh", "Mã chương trình", "Năm tuyển sinh", "Mã phương thức", "Phiên bản hiện tại"]
    out["pts/registration"] = sum(write(pts / "01-dang-ky-tuyen-sinh" / f"{y}.csv", reg_h, r) for y, r in reg.items())
    out["pts/results"] = sum(write(pts / "02-ket-qua-xet-tuyen" / f"{y}.csv", key_h + ["Điểm xét tuyển", "Kết quả xét tuyển"], r)
                             for y, r in res.items())
    out["pts/enrollment"] = sum(write(pts / "03-xac-nhan-nhap-hoc" / f"{y}.csv",
                                      key_h + ["Trạng thái nhập học", "Ngày xác nhận nhập học"], r)
                                for y, r in conf.items())
    return out


# ----------------------------------------------------------------------------- DB
TABLES = [  # thứ tự nạp
    ("semester", "semester_id"), ("faculty", "faculty_id"), ("course", "course_id"), ("major", "major_id"),
    ("program", "program_id"), ("curriculum", "curriculum_id"), ("curriculum_course", "curriculum_course_id"),
    ("position", "position_id"), ("qualification", "qualification_id"), ("employee", "employee_id"),
    ("lecturer", None), ("employee_qualification", None), ("assignment", "assignment_id"),
    ("admission_year", "admission_year_id"), ("admission_method", "admission_method_id"),
    ("applicant", "applicant_id"), ("admission", "admission_id"), ("cohort_class", "cohort_class_id"),
    ("student", "student_id"), ("class", "class_id"), ("class_lecturer", "class_lecturer_id"),
    ("enrollment", "enrollment_id"), ("enrollment_grade", "enrollment_grade_id"),
]
DELETE_ORDER = [
    "DELETE FROM app.gold_record_identity",
    "DELETE FROM app.admission_event",
    "DELETE FROM app.admission_correction",
    "DELETE FROM app.enrollment_grade", "DELETE FROM app.enrollment", "DELETE FROM app.class_lecturer",
    "DELETE FROM app.class", "DELETE FROM app.student", "DELETE FROM app.cohort_class",
    "DELETE FROM app.curriculum_course", "DELETE FROM app.curriculum", "DELETE FROM app.admission",
    "DELETE FROM app.applicant", "DELETE FROM app.program", "DELETE FROM app.major", "DELETE FROM app.faculty",
    "DELETE FROM app.course", "DELETE FROM app.semester", "DELETE FROM app.admission_year",
    "DELETE FROM app.admission_method", "DELETE FROM app.employee_qualification", "DELETE FROM app.lecturer",
    "DELETE FROM app.assignment WHERE employee_id NOT BETWEEN 1 AND 8",
    "DELETE FROM app.employee WHERE employee_id NOT BETWEEN 1 AND 8",
    "DELETE FROM app.qualification",
    "DELETE FROM app.position WHERE position_id NOT IN (SELECT position_id FROM app.assignment)",
]


def env() -> dict[str, str]:
    values = {}
    for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def copy_value(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "t" if v else "f"
    return v


def load_db() -> None:
    import psycopg

    e = env()
    conn = psycopg.connect(host=e.get("DB_HOST", "localhost"), port=int(e.get("DB_PORT", 5434)),
                           user=e["DB_USER"], password=e["DB_PASSWORD"], dbname=e["DB_NAME"], autocommit=False)
    t0 = time.time()
    with conn.transaction(), conn.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout = 0")
        # gold_job dùng lại cho dấu vết: job SUCCEEDED mới nhất của từng dataset, nếu dataset chưa có job
        # thì dùng job của dataset cùng domain + cùng phòng sở hữu.
        cur.execute("""
            SELECT d.dataset_code, d.domain, d.owner_department_id, CAST(d.source_system_id AS text),
                   (SELECT g.job_id FROM app.gold_job g WHERE g.dataset_id = d.dataset_id AND g.status = 'SUCCEEDED'
                    ORDER BY g.finished_at DESC NULLS LAST LIMIT 1)
            FROM app.dataset d WHERE d.status = 'ACTIVE' ORDER BY d.dataset_id""")
        datasets = {r[0]: r for r in cur.fetchall()}
        jobs = {}
        for code, (c, domain, owner, ns, job) in datasets.items():
            if not job:
                job = next(r[4] for r in datasets.values() if r[1] == domain and r[2] == owner and r[4])
            jobs[code] = (ns, job)
        cur.execute("""SELECT a.assignment_id, e.employee_code FROM app.assignment a
                       JOIN app.employee e USING (employee_id) WHERE a.employee_id BETWEEN 1 AND 8""")
        kept_asg = cur.fetchall()
        assert all(a < 1000 for a, _ in kept_asg)

        for stmt in DELETE_ORDER:
            cur.execute(stmt)
        cur.execute("ALTER TABLE app.admission DISABLE TRIGGER admission_revision_guard")
        cur.execute("ALTER TABLE app.admission DISABLE TRIGGER audit_admission_change")
        for table, pk in TABLES:
            rows = db.rows[table]
            if table == "position":
                cur.execute("SELECT position_id FROM app.position")
                existing = {r[0] for r in cur.fetchall()}
                for r in rows:
                    if r["position_id"] in existing:
                        cur.execute("UPDATE app.position SET position_code=%s, position_name=%s, position_level=%s "
                                    "WHERE position_id=%s", (r["position_code"], r["position_name"],
                                                             r["position_level"], r["position_id"]))
                rows = [r for r in rows if r["position_id"] not in existing]
            if not rows:
                continue
            cols = list(rows[0].keys())
            with cur.copy(f'COPY app."{table}" ({", ".join(cols)}) FROM STDIN') as cp:
                for r in rows:
                    cp.write_row([copy_value(r[c]) for c in cols])
            if pk:
                cur.execute(f"SELECT setval(pg_get_serial_sequence('app.\"{table}\"', '{pk}'), "
                            f"(SELECT max({pk}) FROM app.\"{table}\"))")
            print(f"  {table:<24} {len(rows):>9,}")
        cur.execute("ALTER TABLE app.admission ENABLE TRIGGER admission_revision_guard")
        cur.execute("ALTER TABLE app.admission ENABLE TRIGGER audit_admission_change")

        idents = list(db.identities)
        for aid, code in kept_asg:
            idents.append(("HR_DEPARTMENT", "assignment", canonical({"import_assignment": f"PC{aid:06d}"}),
                           {"assignment_id": aid}))
        seen = set()
        with cur.copy("COPY app.gold_record_identity (namespace, entity, source_key, target_key, "
                      "target_fingerprint, last_gold_job_id) FROM STDIN") as cp:
            for ds, entity, sk, target in idents:
                ns, job = jobs[ds]
                if (ns, entity, sk) in seen:
                    continue
                seen.add((ns, entity, sk))
                tk = canonical(target)
                cp.write_row([ns, entity, sk, tk, hashlib.sha256(tk.encode()).hexdigest(), job])
        print(f"  {'gold_record_identity':<24} {len(seen):>9,}")
    conn.autocommit = True
    with conn.cursor() as cur:
        for table, _ in TABLES + [("gold_record_identity", None)]:
            cur.execute(f'ANALYZE app."{table}"')
    conn.close()
    print(f"Nạp DB xong sau {time.time() - t0:.0f}s")


def main(build) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--load", action="store_true", help="ghi vào Postgres (sau khi xuất CSV)")
    ap.add_argument("--no-csv", action="store_true")
    args = ap.parse_args()
    t0 = time.time()
    ctx = build()
    print(f"Sinh dữ liệu xong sau {time.time() - t0:.0f}s")
    for t, rows in db.rows.items():
        print(f"  {t:<24} {len(rows):>9,}")
    print(f"  {'identities':<24} {len(db.identities):>9,}")
    if not args.no_csv:
        counts = export_csv(ctx)
        print("CSV:", OUT)
        for k, v in counts.items():
            print(f"  {k:<28} {v:>9,}")
    if args.load:
        load_db()
