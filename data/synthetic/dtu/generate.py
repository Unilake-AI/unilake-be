# ruff: noqa: B007, B905, E731, N806, RUF015, RUF046, RUF059
"""Sinh bộ dữ liệu lớn mô phỏng ĐH Duy Tân, năm học 2022-2023 đến HK1 2026-2027.

Giữ nguyên: app.dataset, app.app_user, app.department (và nhân viên 1-8 gắn với tài khoản,
cùng phân công/chức vụ của họ). Mọi bảng nghiệp vụ còn lại được xóa và sinh lại, kèm dấu vết
app.gold_record_identity trỏ tới gold_job SUCCEEDED mới nhất của bộ dữ liệu tương ứng, để
dashboard (chỉ đếm bản ghi có dấu vết Gold của dataset ACTIVE) hiển thị được.

    python -m data.synthetic.dtu --csv-only      # chỉ xuất CSV upload
    python -m data.synthetic.dtu --load          # xuất CSV + ghi vào Postgres

Kết quả CSV: outputs/dtu-2022-2026/<phòng>/<dataset>.csv (tiêu đề tiếng Việt theo hợp đồng import).
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from .catalog import (
    BLOCK_COURSES,
    FACULTIES,
    FACULTY_BLOCK,
    GENERAL_COURSES,
    INTERNATIONAL,
    MAJORS,
    ROOMS,
    load_courses,
    unit_faculty,
)
from .names import People, strip_accents

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "outputs" / "dtu-2022-2026"
TODAY = date(2026, 12, 12)
SEED = 20222026

# Số sinh viên nhập học mỗi khóa (năm vào trường). 2020, 2021 là khóa cũ còn đang học trong
# giai đoạn 2022-2026 nên chỉ có hồ sơ sinh viên, không có hồ sơ tuyển sinh.
INTAKE = {2020: 1250, 2021: 1350, 2022: 1500, 2023: 1650, 2024: 1820, 2025: 1980, 2026: 2150}
ADMISSION_YEARS = [2022, 2023, 2024, 2025, 2026]
FIRST_AY, LAST_AY = 2022, 2026  # năm học 2022-2023 .. 2026-2027 (chỉ HK1 của năm cuối)
KEEP_EMPLOYEES = range(1, 9)

# Quy ước giá trị (theo hợp đồng import & repository đọc dữ liệu)
SEMESTER_STATUS = {"past": "COMPLETED", "current": "ONGOING", "future": "UPCOMING"}
COURSE_TYPES = {"general": "General", "block": "Foundation", "major": "Major",
                "elective": "Elective", "project": "Project", "internship": "Internship"}
LETTERS = [(8.5, "A", 4.0), (8.0, "B+", 3.5), (7.0, "B", 3.0), (6.5, "C+", 2.5),
           (5.5, "C", 2.0), (5.0, "D+", 1.5), (4.0, "D", 1.0), (0.0, "F", 0.0)]
SECTIONS = ["A", "C", "E", "G", "I", "K", "M", "O", "Q", "S", "U", "W", "Y",
            "AA", "AC", "AE", "AG", "AI", "AK", "AM", "AO", "AQ", "AS", "AU", "AW", "AY"]

rng = random.Random(SEED)
people = People(random.Random(SEED + 1))


def h(*parts) -> float:
    """Số giả ngẫu nhiên ổn định trong [0,1) theo khóa."""
    digest = hashlib.sha256("|".join(map(str, parts)).encode()).digest()
    return int.from_bytes(digest[:8], "big") / 2**64


def clip(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def letter(total: float) -> tuple[str, float]:
    for floor, grade, value in LETTERS:
        if total >= floor:
            return grade, value
    return "F", 0.0


def canonical(value) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str, separators=(",", ":"))


def abbrev(name: str) -> str:
    words = [w for w in strip_accents(name).replace(",", " ").replace("-", " ").split() if w]
    skip = {"va", "cua", "cho", "trong"}
    return "".join(w[0].upper() for w in words if w.lower() not in skip)


class DB:
    """Bảng nghiệp vụ: tên -> danh sách dict, id tự cấp theo bảng."""

    def __init__(self):
        self.rows: dict[str, list[dict]] = defaultdict(list)
        self.next_id: dict[str, int] = defaultdict(lambda: 1)
        self.identities: list[tuple[str, str, str, dict]] = []  # dataset_code, entity, source_key, target

    def add(self, table: str, row: dict, pk: str | None = None, start: int | None = None) -> int:
        if pk:
            if start and self.next_id[table] < start:
                self.next_id[table] = start
            row = {pk: self.next_id[table], **row}
            self.next_id[table] += 1
        self.rows[table].append(row)
        return row[pk] if pk else 0

    def trace(self, dataset: str, entity: str, source_key, target: dict) -> None:
        self.identities.append((dataset, entity, canonical(source_key), target))


db = DB()


# ----------------------------------------------------------------------------- Học kỳ
def build_semesters():
    sems = []
    for ay in range(FIRST_AY, LAST_AY + 1):
        label = f"{ay}-{ay + 1}"
        k = ay - FIRST_AY
        plan = [
            ("1", f"HK1-{label}", f"Học kỳ I năm học {label}", date(ay, 8, 8 + k % 5), date(ay, 12, 27 + k % 3)),
            ("2", f"HK2-{label}", f"Học kỳ II năm học {label}", date(ay + 1, 1, 5 + k % 6), date(ay + 1, 5, 24 + k % 5)),
            ("H", f"HK3-{label}", f"Học kỳ hè năm học {label}", date(ay + 1, 6, 8 + k % 4), date(ay + 1, 8, 1 + k % 3)),
        ]
        for term, code, name, start, end in plan:
            if start > date(TODAY.year + 1, 6, 30):
                continue
            status = ("past" if end < TODAY else "current" if start <= TODAY else "future")
            sid = db.add("semester", {
                "semester_code": code, "academic_year": label, "start_date": start,
                "end_date": end, "status": SEMESTER_STATUS[status]}, "semester_id")
            db.trace("PDT_HOC_KY", "semester", {"natural": [code]}, {"semester_id": sid})
            sems.append({"id": sid, "code": code, "name": name, "ay": ay, "term": term,
                         "start": start, "end": end, "state": status})
    return sems


# ----------------------------------------------------------------------------- Danh mục đào tạo
def build_catalog():
    ufac = unit_faculty()
    faculty_ids = {}
    for code, (name, _) in FACULTIES.items():
        fid = db.add("faculty", {"faculty_code": code, "faculty_name": name, "faculty_type": "Faculty",
                                 "status": "ACTIVE", "created_at": datetime(2022, 6, 1, 8, 0)}, "faculty_id")
        faculty_ids[code] = fid
        db.trace("PDT_KHOA", "faculty", {"natural": [code]}, {"faculty_id": fid})

    courses = {}
    for c in load_courses():
        code = c["code"]
        prefix, num = code.rsplit(" ", 1)
        level = int(num[0]) if num[:1].isdigit() else 1
        name = c["name"]
        if "credits" in c:
            credits = c["credits"]
        elif re.search(r"Đồ [Áá]n|CDIO|PBL", name):
            credits = 1 if h(code, "cr") < 0.6 else 2
        elif re.search(r"Thực Tập|Khóa Luận", name, re.I):
            credits = 3 if h(code, "cr") < 0.7 else 5
        elif re.search(r"^(Nói|Nghe|Đọc|Viết)|Level|Luyện Âm|Speaking|Listening|Reading|Writing", name):
            credits = 2 if h(code, "cr") < 0.75 else 1
        elif prefix in ("ANA", "IMD", "SUR", "DEN", "MCH", "PTH", "PHM"):
            credits = 3 if h(code, "cr") < 0.5 else 4
        else:
            credits = 3 if h(code, "cr") < 0.62 else 2
        fac = ufac.get(c["unit"], "DTQT")
        cid = db.add("course", {"course_code": code, "course_name": name, "credit_hours": credits,
                                "status": "ACTIVE"}, "course_id")
        db.trace("PDT_HOC_PHAN", "course", {"natural": [code]}, {"course_id": cid})
        hard = (prefix in ("MTH", "PHY", "ANA", "PTY", "MIB", "CHE") or "Cao Cấp" in name
                or h(code, "hard") < 0.12)
        courses[code] = {"id": cid, "code": code, "name": name, "prefix": prefix, "num": num,
                         "level": level, "credits": credits, "faculty": fac,
                         "difficulty": (-1.5 if hard else 0) + (h(code, "d") - 0.5) * 1.6 - (0.9 if h(code, "vhard") < 0.03 else 0)}
    # vài học phần ngừng giảng dạy (đã thay thế ở khung 2023)
    retired = [c for c in courses.values() if h(c["code"], "retire") < 0.025]
    for c in retired:
        c["retired"] = True
        db.rows["course"][c["id"] - 1]["status"] = "RETIRED"

    majors, programs = [], []
    used_abbr = {}
    for (mcode, mname, fcode, degree, years, fee, weight, prefixes, intl) in MAJORS:
        degree = {"Architect": "Engineer", "Doctor": "Bachelor", "Pharmacist": "Bachelor"}.get(degree, degree)
        mid = db.add("major", {"major_code": mcode, "major_name": mname, "department_id": None,
                               "status": "ACTIVE", "faculty_id": faculty_ids[fcode]}, "major_id")
        db.trace("PDT_NGANH_DAO_TAO", "major", {"natural": [mcode]}, {"major_id": mid})
        ab = abbrev(mname)
        base_ab, n = ab, 0
        while ab in used_abbr.values():
            n += 1
            ab = f"{base_ab}{chr(ord('A') + n)}"
        used_abbr[mcode] = ab
        major = {"id": mid, "code": mcode, "name": mname, "faculty": fcode, "prefixes": prefixes,
                 "weight": weight}
        majors.append(major)
        variants = [("", mname, 1.0, (), 1.0)]
        for suffix in intl:
            label, factor, iprefixes = INTERNATIONAL[suffix]
            variants.append((suffix, f"{mname} ({label})", factor, iprefixes, 0.22))
        for suffix, pname, factor, iprefixes, share in variants:
            pcode = f"{mcode}{'-' + suffix if suffix else ''}"
            # chương trình mới mở: Trí tuệ nhân tạo, Khoa học dữ liệu chỉ tuyển từ 2023/2024
            opened = 2024 if mcode == "7480107" else 2023 if mcode == "7460108" else 2020
            status = "ACTIVE"
            pid = db.add("program", {
                "program_code": pcode, "program_name": pname, "major_id": mid,
                "degree_level": degree, "duration_years": years,
                "tuition_fee_per_credit": round(fee * factor / 1000) * 1000, "status": status},
                "program_id")
            db.trace("PDT_CHUONG_TRINH_DAO_TAO", "program",
                     {"natural": [pcode, pname, mcode, degree]}, {"program_id": pid})
            programs.append({"id": pid, "code": pcode, "name": pname, "major": major,
                             "degree": degree, "years": years, "intl": suffix,
                             "iprefixes": iprefixes, "share": share * weight, "opened": opened,
                             "abbr": used_abbr[mcode] + suffix})
    # Một chương trình dừng tuyển (RETIRED) để danh mục đa dạng
    return faculty_ids, courses, majors, programs


def build_curricula(courses, programs):
    by_prefix = defaultdict(list)
    for c in courses.values():
        by_prefix[c["prefix"]].append(c)
    for v in by_prefix.values():
        v.sort(key=lambda c: c["num"])
    general = {code for code, _ in GENERAL_COURSES}
    curricula = {}
    for p in programs:
        major = p["major"]
        nsem = int(math.ceil(p["years"] * 2))
        block = BLOCK_COURSES[FACULTY_BLOCK[major["faculty"]]]
        base = [(code, sem, "general") for code, sem in GENERAL_COURSES]
        base += [(code, sem, "block") for code, sem in block if code in courses and code not in general]
        taken = {code for code, _, _ in base}
        pool = []
        for prefix in major["prefixes"]:
            for c in by_prefix.get(prefix, []):
                if c["code"] in taken or c["code"] in general:
                    continue
                if c["faculty"] != major["faculty"] and prefix not in major["prefixes"][:2]:
                    continue
                pool.append(c)
                taken.add(c["code"])
        for c in courses.values():  # học phần khác do khoa chủ trì
            if c["faculty"] == major["faculty"] and c["code"] not in taken and c["code"] not in general:
                pool.append(c)
                taken.add(c["code"])
        intl_pool = [c for ip in p["iprefixes"] for c in by_prefix.get(ip, [])]
        target = nsem * 6 - len(base)
        rnd = random.Random(f"{SEED}-{p['code']}")
        rnd.shuffle(pool)
        pool.sort(key=lambda c: (major["prefixes"].index(c["prefix"]) if c["prefix"] in major["prefixes"] else 9)
                  + rnd.random() * 2.5)
        chosen = intl_pool + pool[: max(0, target - len(intl_pool))]
        items = list(base)
        for c in chosen:
            lvl = clip(c["level"], 1, max(1, nsem // 2 + (1 if nsem % 2 else 0)))
            sem = int(clip(2 * lvl - (1 if h(p["code"], c["code"]) < 0.5 else 0), 2, nsem))
            if re.search(r"Đồ [Áá]n|CDIO", c["name"]):
                kind = "project"
            elif re.search(r"Thực Tập", c["name"], re.I):
                kind = "internship"
                sem = nsem
            elif h(p["code"], c["code"], "elective") < 0.17 and lvl >= 3:
                kind = "elective"
            else:
                kind = "major"
            items.append((c["code"], sem, kind))
        curricula[p["code"]] = items

    out = {}
    for p in programs:
        items = curricula[p["code"]]
        versions = [("2021", date(2020, 8, 1), date(2023, 7, 31), "ACTIVE"),
                    ("2023", date(2023, 8, 1), None, "ACTIVE")]
        if h(p["code"], "draft") < 0.18:
            versions.append(("2026", date(2027, 8, 1), None, "DRAFT"))
        for version, eff_from, eff_to, status in versions:
            if p["opened"] > 2021 and version == "2021":
                continue
            ccode = f"KCT-{p['code']}-{version}"
            cname = f"Khung chương trình {p['name']} - phiên bản {version}"
            cid = db.add("curriculum", {"program_id": p["id"], "curriculum_code": ccode,
                                        "curriculum_name": cname[:250], "version": version,
                                        "effective_from": eff_from, "effective_to": eff_to,
                                        "status": status}, "curriculum_id")
            db.trace("PDT_KHUNG_CHUONG_TRINH", "curriculum", {"natural": [p["id"], version]},
                     {"curriculum_id": cid})
            rnd = random.Random(f"{p['code']}-{version}")
            vitems = []
            for code, sem, kind in items:
                c = courses[code]
                if version == "2021" and code == "DS 103":
                    continue
                if version != "2021" and c.get("retired"):
                    continue
                if version == "2026" and kind == "major" and rnd.random() < 0.1:
                    continue
                vitems.append((code, sem, kind))
            if version != "2021" and "DS 103" in courses and all(i[0] != "DS 103" for i in vitems):
                vitems.append(("DS 103", 2, "general"))  # học phần AI cơ bản đưa vào từ khung 2023
            seen_prefix_last = {}
            ordered = sorted(vitems, key=lambda i: (i[1], courses[i[0]]["num"]))
            final = []
            for code, sem, kind in ordered:
                c = courses[code]
                prereq = None
                prev = seen_prefix_last.get(c["prefix"])
                if prev and prev[1] < sem and h(code, p["code"], "pre") < 0.55:
                    prereq = courses[prev[0]]["id"]
                seen_prefix_last[c["prefix"]] = (code, sem)
                ccid = db.add("curriculum_course", {
                    "curriculum_id": cid, "course_id": c["id"], "semester_no": sem,
                    "course_type": COURSE_TYPES[kind], "is_required": kind != "elective",
                    "prerequisite_course_id": prereq}, "curriculum_course_id")
                db.trace("PDT_KHUNG_CHUONG_TRINH", "curriculum_course",
                         {"curriculum_course": [p["id"], version, c["id"]]}, {"curriculum_course_id": ccid})
                final.append({"code": code, "sem": sem, "kind": kind, "prereq": prereq})
            out[(p["code"], version)] = {"id": cid, "code": ccode, "name": cname, "items": final,
                                          "from": eff_from, "to": eff_to, "status": status}
    return out


# ----------------------------------------------------------------------------- Nhân sự
POSITIONS = [
    ("HT", "Hiệu trưởng", "Leadership"), ("PHT", "Phó Hiệu trưởng", "Leadership"),
    ("TK", "Trưởng khoa", "Leadership"), ("PTK", "Phó trưởng khoa", "Leadership"),
    ("TBM", "Trưởng bộ môn", "Management"), ("PTP", "Phó trưởng phòng", "Management"),
    ("GVCC", "Giảng viên cao cấp", "Academic"), ("GVC", "Giảng viên chính", "Academic"),
    ("GV", "Giảng viên", "Academic"), ("TG", "Trợ giảng", "Academic"),
    ("CVC", "Chuyên viên chính", "Staff"), ("CV", "Chuyên viên", "Staff"),
    ("KTV", "Kỹ thuật viên", "Staff"), ("TKK", "Thư ký khoa", "Staff"),
]
QUALIFICATIONS = [
    ("Cử nhân", "Bachelor"), ("Kỹ sư", "Bachelor"), ("Kiến trúc sư", "Bachelor"),
    ("Bác sĩ đa khoa", "Bachelor"), ("Dược sĩ đại học", "Bachelor"), ("Thạc sĩ", "Master"),
    ("Bác sĩ chuyên khoa I", "Master"), ("Tiến sĩ", "Doctorate"), ("Bác sĩ chuyên khoa II", "Doctorate"),
    ("Chứng chỉ ngoại ngữ B2", "Certificate"), ("IELTS 6.5", "Certificate"), ("TOEIC 750", "Certificate"),
    ("JLPT N2", "Certificate"), ("TOPIK 5", "Certificate"), ("HSK 5", "Certificate"),
    ("Chứng chỉ ứng dụng CNTT cơ bản", "Certificate"), ("Chứng chỉ nghiệp vụ sư phạm", "Certificate"),
    ("Chứng chỉ lý luận chính trị cao cấp", "Certificate"), ("Chứng chỉ hành nghề khám bệnh, chữa bệnh", "Certificate"),
    ("Chứng chỉ PMP", "Certificate"), ("Chứng chỉ AWS Solutions Architect", "Certificate"),
    ("Chứng chỉ kế toán viên (CPA Việt Nam)", "Certificate"),
]
INSTITUTIONS_VN = ["Trường ĐH Bách khoa - ĐH Đà Nẵng", "Trường ĐH Kinh tế - ĐH Đà Nẵng",
                   "Trường ĐH Sư phạm - ĐH Đà Nẵng", "Trường ĐH Ngoại ngữ - ĐH Đà Nẵng",
                   "Trường ĐH Duy Tân", "ĐH Bách khoa Hà Nội", "Trường ĐH Bách khoa - ĐHQG TP.HCM",
                   "Trường ĐH Khoa học Tự nhiên - ĐHQG TP.HCM", "Trường ĐH Kinh tế TP.HCM",
                   "Trường ĐH Y - Dược, ĐH Huế", "Trường ĐH Y Hà Nội", "Trường ĐH Y Dược TP.HCM",
                   "Trường ĐH Khoa học - ĐH Huế", "Trường ĐH Luật TP.HCM", "Trường ĐH Kiến trúc TP.HCM",
                   "Trường ĐH Ngoại thương", "Học viện Báo chí và Tuyên truyền", "Trường ĐH Dược Hà Nội",
                   "Trường ĐH Kinh tế Quốc dân", "Trường ĐH Công nghệ - ĐHQG Hà Nội"]
INSTITUTIONS_INTL = ["Carnegie Mellon University (Hoa Kỳ)", "Pennsylvania State University (Hoa Kỳ)",
                     "California State University, Fullerton (Hoa Kỳ)", "Purdue University Northwest (Hoa Kỳ)",
                     "Kyoto University (Nhật Bản)", "Pusan National University (Hàn Quốc)",
                     "Seoul National University (Hàn Quốc)", "National Taiwan University (Đài Loan)",
                     "Monash University (Úc)", "University of Queensland (Úc)", "Université Grenoble Alpes (Pháp)",
                     "Tsinghua University (Trung Quốc)", "University of Groningen (Hà Lan)",
                     "Asian Institute of Technology (Thái Lan)", "Moscow State University (Nga)"]
RESEARCH = {
    "CNTT": ["Kỹ nghệ phần mềm", "Hệ thống thông tin", "Phát triển ứng dụng web", "Điện toán đám mây"],
    "KHMT": ["Trí tuệ nhân tạo", "Học máy", "Khoa học dữ liệu", "Xử lý ngôn ngữ tự nhiên", "Thị giác máy tính"],
    "KTMMT": ["An ninh mạng", "Mạng máy tính", "Internet vạn vật (IoT)", "Pháp chứng số"],
    "DDT": ["Điện tử công suất", "Tự động hóa", "Viễn thông", "Năng lượng tái tạo", "Hệ thống nhúng"],
    "CK": ["Kỹ thuật ô tô", "Cơ điện tử", "Chế tạo máy", "Robot công nghiệp"],
    "XD": ["Kết cấu công trình", "Địa kỹ thuật", "Quản lý dự án xây dựng", "Vật liệu xây dựng"],
    "KTR": ["Quy hoạch đô thị", "Kiến trúc công trình", "Thiết kế nội thất"],
    "MTKHTN": ["Công nghệ môi trường", "Toán ứng dụng", "Vật lý ứng dụng", "Công nghệ thực phẩm"],
    "QTKD": ["Quản trị chiến lược", "Quản trị nhân lực", "Logistics", "Kinh doanh quốc tế"],
    "MKT": ["Marketing số", "Hành vi người tiêu dùng", "Thương mại điện tử"],
    "KTOAN": ["Kế toán tài chính", "Kiểm toán", "Kế toán quản trị"],
    "KTTC": ["Tài chính doanh nghiệp", "Ngân hàng", "Kinh tế phát triển", "Fintech"],
    "DL": ["Quản trị du lịch", "Quản trị khách sạn", "Du lịch bền vững", "Tổ chức sự kiện"],
    "LUAT": ["Luật dân sự", "Luật kinh tế", "Luật hình sự", "Luật quốc tế"],
    "KHXHNV": ["Văn học Việt Nam", "Truyền thông đa phương tiện", "Báo chí", "Văn hóa học"],
    "QHQT": ["Quan hệ quốc tế", "Quan hệ công chúng", "Tâm lý học"],
    "TA": ["Ngôn ngữ học tiếng Anh", "Biên - phiên dịch", "Phương pháp giảng dạy tiếng Anh"],
    "TTQ": ["Ngôn ngữ Trung Quốc", "Biên - phiên dịch tiếng Trung"],
    "THQ": ["Ngôn ngữ Hàn Quốc", "Hàn Quốc học"],
    "TNB": ["Ngôn ngữ Nhật", "Nhật Bản học"],
    "Y": ["Nội khoa", "Ngoại khoa", "Giải phẫu học", "Y học cộng đồng", "Nhi khoa", "Sản phụ khoa"],
    "DUOC": ["Dược lý", "Hóa dược", "Bào chế", "Dược liệu"],
    "RHM": ["Nha khoa phục hồi", "Chỉnh nha", "Phẫu thuật hàm mặt"],
    "DD": ["Điều dưỡng nội - ngoại", "Điều dưỡng cộng đồng"],
    "KTYH": ["Xét nghiệm y học", "Chẩn đoán hình ảnh"],
    "MTUD": ["Thiết kế đồ họa", "Thiết kế thời trang"],
    "NT": ["Thanh nhạc", "Âm nhạc học"],
    "DTQT": ["Giáo dục quốc tế", "Quản trị chương trình liên kết", "Khoa học máy tính"],
}


def build_hr(courses, curricula, programs):
    # Giữ chức vụ TP, NV (id 1, 2) đang gắn với phân công của tài khoản 1-8
    db.rows["position"] += [
        {"position_id": 1, "position_code": "TP", "position_name": "Trưởng phòng", "position_level": "Management"},
        {"position_id": 2, "position_code": "NV", "position_name": "Nhân viên", "position_level": "Staff"},
    ]
    db.next_id["position"] = 3
    pos = {"TP": 1, "NV": 2}
    for code, name, level in POSITIONS:
        pos[code] = db.add("position", {"position_code": code, "position_name": name,
                                        "position_level": level}, "position_id")
    for code, pid in pos.items():
        db.trace("HR_POSITION", "position", {"natural": [code]}, {"position_id": pid})
    qual = {}
    for name, kind in QUALIFICATIONS:
        qual[name] = db.add("qualification", {"qualification_name": name, "qualification_type": kind},
                            "qualification_id")
        db.trace("HR_QUALIFICATION", "qualification", {"natural": [name]}, {"qualification_id": qual[name]})

    # Nhu cầu giảng viên theo khoa (tỷ lệ với số học phần khoa chủ trì)
    fac_courses = defaultdict(float)
    by_code = {p["code"]: p for p in programs}
    for (pcode, version), cur in curricula.items():
        if version == "2026":
            continue
        for it in cur["items"]:
            fac_courses[courses[it["code"]]["faculty"]] += by_code[pcode]["share"]
    total_lecturers = 420
    total_w = sum(fac_courses.values())
    demand = {f: max(5, round(total_lecturers * n / total_w)) for f, n in fac_courses.items()}
    for f in FACULTIES:
        demand.setdefault(f, 4)

    employees = []
    emails = set()
    kept = [
        ("DEMO-NV001", "Nguyễn Hữu Phước"), ("DEMO-NV002", "Trần Thị Mỹ Hạnh"), ("DEMO-NV003", "Lê Văn Hòa"),
        ("DEMO-NV004", "Võ Thị Thanh Tâm"), ("DEMO-NV005", "Đỗ Minh Khôi"), ("DEMO-NV006", "Bùi Thị Kim Oanh"),
        ("DEMO-NV007", "Ngô Thị Hồng Nhung"), ("DEMO-NV008", "Phan Quốc Việt"),
    ]
    db.next_id["employee"] = 9

    def email_for(name: str) -> str:
        base = people.login(name)
        candidate, i = f"{base}@unilake.edu.vn", 1
        while candidate in emails:
            i += 1
            candidate = f"{base}{i}@unilake.edu.vn"
        emails.add(candidate)
        return candidate

    def new_employee(code, kind, faculty=None, dept=None, female=0.5, hire_from=2005):
        g = people.gender(female)
        name = people.name(g)
        hire = date(hire_from, 1, 1) + timedelta(days=rng.randrange((TODAY - date(hire_from, 1, 1)).days))
        # tuyển nhiều hơn trong 2022-2026 (mở rộng quy mô)
        if rng.random() < 0.28:
            hire = date(2022, 1, 1) + timedelta(days=rng.randrange((TODAY - date(2022, 1, 1)).days))
        age_at_hire = rng.randint(23, 45)
        born = people.birth(hire.year - age_at_hire)
        r = rng.random()
        status = ("ACTIVE" if r < 0.89 else "ON_LEAVE" if r < 0.915 else "RESIGNED" if r < 0.965
                  else "RETIRED" if r < 0.985 else "INACTIVE")
        if status == "RETIRED":
            born = people.birth(TODAY.year - rng.randint(60, 64))
            hire = min(hire, date(2012, 9, 1))
        emp = {"employee_code": code, "full_name": name,
               "date_of_birth": born if rng.random() > 0.015 else None, "gender": g,
               "email": email_for(name) if rng.random() > 0.02 else None,
               "phone": people.phone() if rng.random() > 0.04 else None,
               "hire_date": hire, "employee_status": status}
        eid = db.add("employee", emp, "employee_id")
        db.trace("HR_LECTURER" if kind == "lecturer" else "HR_EMPLOYEE", "employee",
                 {"natural": [code]}, {"employee_id": eid})
        e = {"id": eid, **emp, "kind": kind, "faculty": faculty, "dept": dept}
        employees.append(e)
        return e

    for i, (code, name) in enumerate(kept, start=1):
        db.trace("HR_EMPLOYEE", "employee", {"natural": [code]}, {"employee_id": i})

    lecturers_by_fac = defaultdict(list)
    seq = 0
    for fac, n in sorted(demand.items()):
        female = 0.68 if fac in ("TA", "TTQ", "THQ", "TNB", "DD", "KTOAN", "DL", "MKT") else 0.3 if fac in (
            "CNTT", "KHMT", "KTMMT", "DDT", "CK", "XD") else 0.5
        for _ in range(n):
            seq += 1
            e = new_employee(f"GV{seq:05d}", "lecturer", faculty=fac, female=female)
            lecturers_by_fac[fac].append(e)
    staff_plan = {"PTS": 32, "PDT": 58, "PNS": 26}
    dept_ids = {"PTS": 1, "PDT": 2, "PNS": 3}
    staff = []
    for dept, n in staff_plan.items():
        for _ in range(n):
            seq += 1
            staff.append(new_employee(f"NV{seq:05d}", "staff", dept=dept, female=0.62, hire_from=2008))

    # Giảng viên: học vị, học hàm
    for fac, lst in lecturers_by_fac.items():
        for e in lst:
            r = rng.random()
            medical = fac in ("Y", "RHM", "DUOC")
            if medical and r < 0.25:
                degree = "Bác sĩ chuyên khoa II" if fac != "DUOC" else "Dược sĩ chuyên khoa II"
            elif r < 0.36:
                degree = "Tiến sĩ"
            elif r < 0.93:
                degree = "Thạc sĩ"
            else:
                degree = "Kỹ sư" if fac in ("CNTT", "KHMT", "KTMMT", "DDT", "CK", "XD") else "Cử nhân"
            title = None
            if degree == "Tiến sĩ":
                t = rng.random()
                title = "Giáo sư" if t < 0.04 else "Phó Giáo sư" if t < 0.3 else None
            e["degree"], e["title"] = degree, title
            code_deg = {"Tiến sĩ": "TS", "Thạc sĩ": "ThS", "Kỹ sư": "KS", "Cử nhân": "CN"}.get(degree, "TS")
            code_title = {"Giáo sư": "GS", "Phó Giáo sư": "PGS"}.get(title)
            db.add("lecturer", {"employee_id": e["id"], "academic_degree": code_deg, "academic_title": code_title,
                                "research_field": rng.choice(RESEARCH.get(fac, ["Giáo dục đại học"]))})
            db.trace("HR_LECTURER", "lecturer", {"employee_code": e["employee_code"]}, {"employee_id": e["id"]})

    # Bằng cấp
    def add_qual(e, name, year, intl=False):
        key = (e["id"], qual[name])
        if key in e.setdefault("_q", set()):
            return
        e["_q"].add(key)
        inst = rng.choice(INSTITUTIONS_INTL if intl else INSTITUTIONS_VN)
        db.add("employee_qualification", {"employee_id": e["id"], "qualification_id": qual[name],
                                          "institution": inst, "year_obtained": year})
        db.trace("HR_DEPARTMENT", "employee_qualification", [e["id"], qual[name]],
                 {"employee_id": e["id"], "qualification_id": qual[name]})

    for e in employees:
        born_year = (e["date_of_birth"] or date(1985, 1, 1)).year
        tech = e.get("faculty") in ("CNTT", "KHMT", "KTMMT", "DDT", "CK", "XD")
        medical = e.get("faculty") in ("Y", "RHM")
        first = "Bác sĩ đa khoa" if medical else "Dược sĩ đại học" if e.get("faculty") == "DUOC" else (
            "Kiến trúc sư" if e.get("faculty") == "KTR" else "Kỹ sư" if tech else "Cử nhân")
        add_qual(e, first, born_year + 22)
        if e["kind"] == "lecturer":
            d = e["degree"]
            if d in ("Thạc sĩ", "Tiến sĩ") or "chuyên khoa" in d:
                add_qual(e, "Thạc sĩ" if "chuyên khoa" not in d else "Bác sĩ chuyên khoa I",
                         born_year + rng.randint(25, 29), intl=rng.random() < 0.18)
            if d == "Tiến sĩ" or d.endswith("II"):
                add_qual(e, "Tiến sĩ" if d == "Tiến sĩ" else "Bác sĩ chuyên khoa II",
                         born_year + rng.randint(31, 38), intl=rng.random() < 0.35)
            if rng.random() < 0.55:
                add_qual(e, "Chứng chỉ nghiệp vụ sư phạm", born_year + rng.randint(24, 30))
            lang = {"TTQ": "HSK 5", "THQ": "TOPIK 5", "TNB": "JLPT N2"}.get(e["faculty"], "IELTS 6.5")
            if rng.random() < 0.5:
                add_qual(e, lang, born_year + rng.randint(22, 32), intl=True)
            if tech and rng.random() < 0.08:
                add_qual(e, "Chứng chỉ AWS Solutions Architect", rng.randint(2019, 2026), intl=True)
            if medical and rng.random() < 0.7:
                add_qual(e, "Chứng chỉ hành nghề khám bệnh, chữa bệnh", born_year + rng.randint(24, 28))
        else:
            if rng.random() < 0.25:
                add_qual(e, "Thạc sĩ", born_year + rng.randint(26, 32))
            if rng.random() < 0.55:
                add_qual(e, rng.choice(["Chứng chỉ ngoại ngữ B2", "TOEIC 750"]), born_year + rng.randint(22, 30))
            if rng.random() < 0.45:
                add_qual(e, "Chứng chỉ ứng dụng CNTT cơ bản", born_year + rng.randint(21, 28))
            if e["dept"] == "PNS" and rng.random() < 0.1:
                add_qual(e, "Chứng chỉ PMP", rng.randint(2018, 2026), intl=True)
            if rng.random() < 0.06:
                add_qual(e, "Chứng chỉ lý luận chính trị cao cấp", born_year + rng.randint(35, 45))

    # Phân công: bảng department chỉ có 3 phòng (PTS, PDT, PNS). Giảng viên thuộc quản lý
    # chuyên môn của Phòng Đào tạo; cán bộ hành chính theo phòng công tác.
    # Phân công của tài khoản 1-8 giữ nguyên (đọc lại từ DB khi nạp), chỉ dựng dấu vết.
    asg_seq = 0

    def assign(e, dept, position, start, end=None, primary=True, status="ACTIVE"):
        nonlocal asg_seq
        asg_seq += 1
        aid = db.add("assignment", {"employee_id": e["id"], "department_id": dept_ids[dept],
                                    "position_id": pos[position], "start_date": start, "end_date": end,
                                    "is_primary": primary, "assignment_status": status},
                     "assignment_id", start=1000)
        db.trace("HR_DEPARTMENT", "assignment", {"import_assignment": f"PC{aid:06d}"}, {"assignment_id": aid})

    for fac, lst in lecturers_by_fac.items():
        lst.sort(key=lambda e: e["hire_date"])
        for i, e in enumerate(lst):
            departed = e["employee_status"] in ("RESIGNED", "RETIRED", "INACTIVE")
            end = None
            if departed:
                end = min(TODAY - timedelta(days=rng.randint(20, 900)), date(2026, 11, 30))
                end = max(end, e["hire_date"] + timedelta(days=200))
            role = ("TK" if i == 0 else "PTK" if i in (1, 2) else "TBM" if i < 6 else
                    "GVCC" if e.get("title") else "GVC" if e["degree"] == "Tiến sĩ" or rng.random() < 0.15
                    else "TG" if (TODAY - e["hire_date"]).days < 500 and rng.random() < 0.4 else "GV")
            status = "ENDED" if departed else "ACTIVE"
            if role in ("TK", "PTK", "TBM") and (TODAY - e["hire_date"]).days > 1500:
                # trước khi giữ chức vụ quản lý là giảng viên
                promo = e["hire_date"] + timedelta(days=rng.randint(900, 1400))
                assign(e, "PDT", "GV", e["hire_date"], promo - timedelta(days=1), True, "ENDED")
                assign(e, "PDT", role, promo, end, True, status)
                assign(e, "PDT", "GVC", promo, end, False, status)
            elif rng.random() < 0.985 or departed:
                assign(e, "PDT", role, e["hire_date"], end, True, status)
            # ~1.5% giảng viên chưa có phân công -> cảnh báo hồ sơ
    for e in staff:
        departed = e["employee_status"] in ("RESIGNED", "RETIRED", "INACTIVE")
        end = (max(e["hire_date"] + timedelta(days=180), TODAY - timedelta(days=rng.randint(20, 900)))
               if departed else None)
        r = rng.random()
        role = "PTP" if r < 0.05 else "CVC" if r < 0.25 else "KTV" if r < 0.33 else "CV" if r < 0.8 else "NV"
        if (TODAY - e["hire_date"]).days > 2500 and role in ("CVC", "PTP"):
            promo = e["hire_date"] + timedelta(days=rng.randint(1500, 2400))
            assign(e, e["dept"], "CV", e["hire_date"], promo - timedelta(days=1), True, "ENDED")
            assign(e, e["dept"], role, promo, end, True, "ENDED" if departed else "ACTIVE")
        else:
            assign(e, e["dept"], role, e["hire_date"], end, True, "ENDED" if departed else "ACTIVE")
        if rng.random() < 0.04 and not departed:  # kiêm nhiệm phòng khác
            other = rng.choice([d for d in dept_ids if d != e["dept"]])
            assign(e, other, "CV", TODAY - timedelta(days=rng.randint(60, 700)), None, False, "ACTIVE")
    # một vài phân công đã hết hạn nhưng chưa cập nhật trạng thái (để có cảnh báo)
    for row in rng.sample(db.rows["assignment"], 6):
        if row["end_date"] is None and row["assignment_status"] == "ACTIVE":
            row["end_date"] = TODAY - timedelta(days=rng.randint(5, 60))
    return lecturers_by_fac, employees


# ----------------------------------------------------------------------------- Tuyển sinh
METHODS = [
    ("THPT", "Xét kết quả thi tốt nghiệp THPT", 30, "Tổng điểm 3 môn theo tổ hợp, cộng điểm ưu tiên", 2022),
    ("HOCBA", "Xét học bạ THPT", 30, "Tổng điểm trung bình 3 môn lớp 12 theo tổ hợp", 2022),
    ("DGNL", "Xét điểm thi Đánh giá năng lực ĐHQG TP.HCM", 1200, "Thang điểm 1200", 2022),
    ("TT", "Xét tuyển thẳng và ưu tiên xét tuyển", 30, "Theo quy chế tuyển sinh của Bộ GD&ĐT", 2022),
    ("DGTD", "Xét điểm thi Đánh giá tư duy ĐH Bách khoa Hà Nội", 100, "Thang điểm 100", 2024),
    ("QT", "Xét chứng chỉ quốc tế (SAT, IELTS) kết hợp học bạ", 30, "Quy đổi về thang 30", 2023),
]


def build_admissions(programs):
    year_ids = {}
    for y in sorted(set(INTAKE) | set(ADMISSION_YEARS)):
        label = f"{y}-{y + 1}"
        yid = db.add("admission_year", {"year_label": label, "start_date": date(y, 1, 1),
                                        "end_date": date(y, 12, 31), "status": "CLOSED",
                                        "created_at": datetime(y, 1, 2, 9, 0)}, "admission_year_id")
        year_ids[y] = yid
        db.trace("PTS_NAM_TUYEN_SINH", "admission_year", {"natural": [label]}, {"admission_year_id": yid})
    mids = {}
    for code, name, mx, desc, since in METHODS:
        mids[code] = db.add("admission_method", {"method_code": code, "method_name": name, "max_score": mx,
                                                 "description": desc, "is_active": True}, "admission_method_id")
        db.trace("PTS_PHUONG_THUC_XET_TUYEN", "admission_method", {"natural": [code]},
                 {"admission_method_id": mids[code]})

    # Điểm chuẩn THPT theo ngành (thang 30), các phương thức khác suy ra
    def cutoff(p, y, method):
        base = {"7720101": 23.0, "7720501": 22.8, "7720201": 21.0, "7720301": 19.0, "7720601": 19.0,
                "7720602": 19.0}.get(p["major"]["code"], 15.0 + 3.5 * h(p["major"]["code"], "cut"))
        base += (y - 2022) * 0.35 * (1 if h(p["code"], "trend") < 0.7 else -0.6)
        base += 0.5 if p["intl"] else 0
        if method == "THPT":
            return clip(base, 14, 25.5)
        if method in ("HOCBA", "QT", "TT"):
            return clip(base + 3.2, 18, 27.5)
        if method == "DGNL":
            return 600 + (base - 14) * 28
        return 50 + (base - 14) * 2.2  # DGTD

    def score(method, ability):
        if method == "THPT":
            v = clip(18.6 + 3.6 * ability + rng.gauss(0, 1.3), 9.5, 29.75)
            return round(round(v * 4) / 4 + rng.choice([0, 0, 0, 0.25, 0.5, 0.75]), 2)
        if method in ("HOCBA", "QT", "TT"):
            return round(clip(22.6 + 2.6 * ability + rng.gauss(0, 1.0), 15, 30), 2)
        if method == "DGNL":
            return float(int(clip(690 + 115 * ability + rng.gauss(0, 35), 380, 1080)))
        return round(clip(56 + 13 * ability + rng.gauss(0, 4), 20, 95), 2)

    open_programs = lambda y: [p for p in programs if p["opened"] <= y]
    confirmed = defaultdict(list)  # (year) -> list of dict(applicant, admission, program)
    ts_seq = 0
    for y in ADMISSION_YEARS:
        progs = open_programs(y)
        weights = [p["share"] * (1.25 if p["major"]["code"] in ("7510605", "7480107", "7460108", "7340122")
                                 and y >= 2024 else 1) for p in progs]
        target_conf = INTAKE[y]
        n_applicants = int(target_conf / 0.53)
        methods = [m for m in METHODS if m[4] <= y]
        mweights = {"THPT": 34, "HOCBA": 44, "DGNL": 9, "TT": 3, "DGTD": 4, "QT": 6}
        late_round = y == 2026  # đợt xét bổ sung cuối năm còn hồ sơ chưa có kết quả
        for _ in range(n_applicants):
            ts_seq += 1
            code = f"TS{y}{ts_seq:06d}"
            g = people.gender(0.52)
            old, new, pcode = people.province()
            prov = new if y >= 2026 else old
            born = people.birth(y - 18 if rng.random() < 0.93 else y - rng.randint(19, 21))
            name = people.name(g)
            applied_at = datetime(y, rng.randint(2, 8), rng.randint(1, 28), rng.randint(7, 22), rng.randint(0, 59))
            aid = db.add("applicant", {
                "national_id": people.national_id(pcode, g, born), "full_name": name,
                "date_of_birth": born, "gender": g,
                "phone": people.phone() if rng.random() > 0.01 else None,
                "email": f"{people.login(name)}{rng.randint(1, 9999):04d}@example.com",
                "high_school_name": people.school(old), "province": prov,
                "created_at": applied_at}, "applicant_id")
            db.trace("PTS_DANG_KY_XET_TUYEN", "applicant", [code], {"applicant_id": aid})
            ability = rng.gauss(0, 1)
            nwish = rng.choices([1, 2, 3], [45, 35, 20])[0]
            wishes = []
            chosen = set()
            while len(wishes) < nwish:
                p = rng.choices(progs, weights)[0]
                if p["code"] in chosen:
                    continue
                chosen.add(p["code"])
                m = rng.choices([m[0] for m in methods], [mweights[m[0]] for m in methods])[0]
                wishes.append((p, m))
            accepted_done = False
            pending = late_round and rng.random() < 0.025
            for rank, (p, m) in enumerate(wishes, start=1):
                sc = score(m, ability + (0.4 if m == "TT" else 0))
                cut = cutoff(p, y, m)
                passed = m == "TT" or sc >= cut
                if m == "THPT":
                    app_date = date(y, 7, rng.randint(18, 31))
                elif m == "DGNL":
                    app_date = date(y, rng.choice([5, 6]), rng.randint(1, 30))
                else:
                    app_date = applied_at.date()
                if pending:
                    status, enr, edate, sc_out = "APPLIED", None, None, None
                    app_date = date(y, rng.randint(10, 12), rng.randint(1, 10))
                elif passed and not accepted_done:
                    accepted_done = True
                    status = "ACCEPTED"
                    r = rng.random()
                    if y == 2026 and r < 0.03:
                        enr, edate = "PENDING", None
                    elif r < 0.71:
                        enr, edate = "CONFIRMED", date(y, 8, 15) + timedelta(days=rng.randint(0, 28))
                    elif r < 0.95:
                        enr, edate = "DECLINED", None
                    else:
                        enr, edate = "WITHDRAWN", None
                    sc_out = sc
                else:
                    status, enr, edate, sc_out = ("WAITLISTED" if passed and rng.random() < 0.05 else "REJECTED"), None, None, sc
                adm = db.add("admission", {
                    "applicant_id": aid, "program_id": p["id"], "preference_rank": rank,
                    "admission_method_id": mids[m], "admission_year_id": year_ids[y],
                    "application_date": app_date, "admission_score": sc_out, "admission_status": status,
                    "created_at": datetime.combine(app_date, datetime.min.time()) + timedelta(hours=rng.randint(8, 20)),
                    "enrollment_status": enr, "enrollment_date": edate,
                    "revision": 1 + (status != "APPLIED") + (enr is not None and enr != "PENDING")},
                    "admission_id")
                db.trace("PTS_DANG_KY_XET_TUYEN", "admission",
                         {"registration": [code, p["code"], f"{y}-{y + 1}", m]}, {"admission_id": adm})
                if enr == "CONFIRMED":
                    confirmed[y].append({"applicant_id": aid, "admission_id": adm, "program": p,
                                         "name": name, "gender": g, "born": born, "ts": code,
                                         "edate": edate, "ability": ability})
    return year_ids, confirmed


# ----------------------------------------------------------------------------- Sinh viên
def build_students(programs, year_ids, confirmed, lecturers_by_fac):
    students = []
    for y in sorted(INTAKE):
        if y in confirmed:
            pool = confirmed[y]
        else:  # khóa cũ: không có hồ sơ tuyển sinh trong hệ thống
            progs = [p for p in programs if p["opened"] <= y]
            pool = []
            for _ in range(INTAKE[y]):
                p = rng.choices(progs, [p["share"] for p in progs])[0]
                g = people.gender(0.5)
                pool.append({"applicant_id": None, "admission_id": None, "program": p,
                             "name": people.name(g), "gender": g, "born": people.birth(y - 18),
                             "edate": date(y, 9, 5), "ability": rng.gauss(0, 1)})
        K = y - 1994  # ĐH Duy Tân: khóa K28 nhập học năm 2022
        by_prog = defaultdict(list)
        for s in pool:
            by_prog[s["program"]["code"]].append(s)
        for pcode, lst in sorted(by_prog.items()):
            p = lst[0]["program"]
            ncohort = max(1, math.ceil(len(lst) / 55))
            fac = p["major"]["faculty"]
            cohorts = []
            for i in range(ncohort):
                ccode = f"K{K}{p['abbr']}{i + 1:02d}"[:30]
                cname = f"Lớp K{K} {p['name']} {i + 1}"[:200]
                adv = rng.choice(lecturers_by_fac.get(fac) or lecturers_by_fac["DTQT"])
                graduated = y + p["years"] <= 2026.5
                cid = db.add("cohort_class", {"cohort_code": ccode, "cohort_name": cname,
                                              "program_id": p["id"], "admission_year_id": year_ids[y],
                                              "advisor_lecturer_id": adv["id"] if rng.random() > 0.03 else None,
                                              "status": "RETIRED" if graduated else "ACTIVE"}, "cohort_class_id")
                db.trace("PDT_LOP_SINH_HOAT", "cohort_class",
                         {"natural": [ccode, cname, p["code"], f"{y}-{y + 1}"]}, {"cohort_class_id": cid})
                cohorts.append(cid)
            for idx, s in enumerate(lst, start=1):
                scode = f"{K}{p['major']['code'][1:]}{idx + (5000 if p['intl'] else 0):04d}"
                nsem = int(math.ceil(p["years"] * 2))
                r = rng.random()
                drop_at = None
                suspend_at = None
                if r < 0.11 - 0.03 * max(0, s["ability"]):
                    drop_at = rng.choices(range(1, nsem + 1), [6, 5, 4, 3] + [1] * (nsem - 4))[0]
                elif r < 0.145:
                    suspend_at = rng.randint(2, nsem)
                s.update({"code": scode, "K": K, "year": y, "nsem": nsem, "drop_at": drop_at,
                          "suspend_at": suspend_at, "cohort": cohorts[(idx - 1) % ncohort],
                          "delay": rng.random() < 0.07})
                students.append(s)
    return students


def semester_index(student, sem):
    if sem["term"] == "H":
        return None
    return (sem["ay"] - student["year"]) * 2 + int(sem["term"])


def finalize_students(students, sems):
    current = [s for s in sems if s["state"] == "current"][0]
    cur_idx = None
    for st in students:
        cur_idx = semester_index(st, current)
        if st["drop_at"] and st["drop_at"] < cur_idx:
            status = "DROPPED"
        elif st["suspend_at"] and st["suspend_at"] <= cur_idx and st["suspend_at"] >= cur_idx - 3:
            status = "SUSPENDED"
        elif cur_idx > st["nsem"] + (2 if st["delay"] else 0):
            status = "GRADUATED"
        else:
            status = "ACTIVE"
        if st["suspend_at"] and st["suspend_at"] < cur_idx - 3:
            st["suspend_at"] = None  # đã quay lại học
        st["status"] = status
        sid = db.add("student", {
            "student_code": st["code"], "applicant_id": st["applicant_id"], "admission_id": st["admission_id"],
            "full_name": st["name"], "date_of_birth": st["born"] if rng.random() > 0.004 else None,
            "gender": st["gender"], "program_id": st["program"]["id"],
            "admission_year_id": None, "student_status": status,
            "created_at": datetime.combine(st["edate"], datetime.min.time()) + timedelta(hours=10),
            "cohort_class_id": st["cohort"]}, "student_id")
        st["id"] = sid
        db.trace("PDT_SINH_VIEN", "student", {"natural": [st["code"]]}, {"student_id": sid})


# ----------------------------------------------------------------------------- Lớp học phần, đăng ký, điểm
def build_teaching(students, sems, curricula, courses, lecturers_by_fac):
    lect_effect = {}
    load = defaultdict(int)
    plan = defaultdict(list)  # (sem_id, course_code) -> [(student, kind)]
    for st in students:
        p = st["program"]
        version = "2021" if st["year"] <= 2022 and (p["code"], "2021") in curricula else "2023"
        items = curricula[(p["code"], version)]["items"]
        st["curr"] = items
        for sem in sems:
            if sem["state"] == "future" or sem["term"] == "H":
                continue
            idx = semester_index(st, sem)
            if idx is None or idx < 1 or idx > st["nsem"]:
                continue
            if st["drop_at"] and idx > st["drop_at"]:
                continue
            if st["suspend_at"] and st["suspend_at"] <= idx < st["suspend_at"] + 2:
                continue
            for it in items:
                if it["sem"] != idx:
                    continue
                if it["kind"] == "elective" and h(st["code"], it["code"]) > 0.55:
                    continue
                plan[(sem["id"], it["code"])].append(st)

    sem_by_id = {s["id"]: s for s in sems}
    summer_of = {s["ay"]: s for s in sems if s["term"] == "H" and s["state"] != "future"}
    enroll_seq = 0
    retakes = defaultdict(list)

    def lecturer_for(course, sem_id):
        fac = course["faculty"]
        pool = [e for e in (lecturers_by_fac.get(fac) or lecturers_by_fac["DTQT"])
                if e["hire_date"] <= sem_by_id[sem_id]["start"] and
                (e["employee_status"] in ("ACTIVE", "ON_LEAVE") or
                 sem_by_id[sem_id]["end"] < TODAY - timedelta(days=400))]
        if not pool:
            pool = lecturers_by_fac.get(fac) or lecturers_by_fac["DTQT"]
        best = min(rng.sample(pool, min(4, len(pool))), key=lambda e: load[(e["id"], sem_id)])
        if load[(best["id"], sem_id)] >= 7:  # khoa quá tải: mời giảng viên cùng khối ngành
            group = FACULTY_BLOCK.get(fac, "tech")
            wider = [e for f, lst in lecturers_by_fac.items() if FACULTY_BLOCK.get(f) == group for e in lst
                     if e["employee_status"] in ("ACTIVE", "ON_LEAVE") and e["hire_date"] <= sem_by_id[sem_id]["start"]]
            if wider:
                best = min(rng.sample(wider, min(12, len(wider))), key=lambda e: load[(e["id"], sem_id)])
        load[(best["id"], sem_id)] += 1
        return best

    def make_classes(sem, course, roster, summer=False):
        nonlocal enroll_seq
        if len(roster) < (8 if summer else 5):
            return  # không đủ sinh viên: học phần không mở lớp kỳ này
        cap_choices = [40, 45, 50, 60] if course["prefix"] not in ("ENG", "PHI", "POS", "HIS", "LAW") else [50, 60, 80, 100]
        if summer:
            cap_choices = [30, 40, 45]
        cap = rng.choice(cap_choices)
        if len(roster) < cap * 0.7:  # ngành nhỏ: mở lớp sĩ số nhỏ
            cap = max(20, int(round(len(roster) * rng.uniform(1.0, 1.35) / 5) * 5))
        nsec = max(1, round(len(roster) / (cap * rng.uniform(0.8, 1.0))))
        while len(roster) / nsec > cap * 1.08:
            nsec += 1
        rng.shuffle(roster)
        chunks = [roster[i::nsec] for i in range(nsec)]
        ay_code = f"{str(sem['ay'])[2:]}{str(sem['ay'] + 1)[2:]}"
        for si, chunk in enumerate(chunks):
            section = SECTIONS[si % len(SECTIONS)] + ("" if si < len(SECTIONS) else str(si // len(SECTIONS)))
            ccode = f"{course['code'].replace(' ', '')}-{ay_code}-{sem['term']}-{section}"
            c_cap = cap if rng.random() > 0.05 else max(20, len(chunk) - rng.randint(1, 6))  # vài lớp vượt sĩ số
            if rng.random() < 0.06 and len(chunk) > 10:
                c_cap = int(len(chunk) / rng.uniform(0.3, 0.48))  # lớp vắng
            c_cap = min(200, max(c_cap, 10))
            state = sem["state"]
            status = "COMPLETED" if state == "past" else "INPROGRESS"
            cid = db.add("class", {"class_code": ccode, "course_id": course["id"], "semester_id": sem["id"],
                                   "max_capacity": c_cap, "room": rng.choice(ROOMS), "class_status": status},
                         "class_id")
            db.trace("PDT_LOP_HOC_PHAN", "class", {"natural": [ccode]}, {"class_id": cid})
            lec = lecturer_for(course, sem["id"])
            effect = lect_effect.setdefault(lec["id"], rng.gauss(0, 0.32))
            clid = db.add("class_lecturer", {"class_id": cid, "lecturer_id": lec["id"],
                                             "teaching_role": "PRIMARY_LECTURER", "is_primary": True,
                                             "assigned_from": sem["start"], "assigned_to": sem["end"]},
                          "class_lecturer_id")
            db.trace("PDT_PHAN_CONG_GIANG_DAY", "class_lecturer",
                     {"natural": [ccode, lec["employee_code"]]}, {"class_lecturer_id": clid})
            if len(chunk) > 70 and rng.random() < 0.5:  # lớp đông có trợ giảng
                ta = lecturer_for(course, sem["id"])
                if ta["id"] != lec["id"]:
                    clid = db.add("class_lecturer", {"class_id": cid, "lecturer_id": ta["id"],
                                                     "teaching_role": "ASSISTANT_LECTURER", "is_primary": False,
                                                     "assigned_from": sem["start"], "assigned_to": sem["end"]},
                                  "class_lecturer_id")
                    db.trace("PDT_PHAN_CONG_GIANG_DAY", "class_lecturer",
                             {"natural": [ccode, ta["employee_code"]]}, {"class_lecturer_id": clid})
            # chấm điểm của lớp hiện hành: một phần lớp đã thi sớm
            graded_now = state == "past" or (state == "current" and rng.random() < 0.12)
            mid_now = state == "past" or rng.random() < 0.88
            for st in chunk:
                enroll_seq += 1
                reg = sem["start"] - timedelta(days=rng.randint(3, 25))
                withdrawn = rng.random() < 0.018
                status_e = ("WITHDRAWN" if withdrawn else "COMPLETED" if state == "past" else "REGISTERED")
                eid = db.add("enrollment", {"student_id": st["id"], "class_id": cid, "enrollment_date": reg,
                                            "enrollment_status": status_e,
                                            "created_at": datetime.combine(reg, datetime.min.time()) + timedelta(hours=9)},
                             "enrollment_id")
                db.trace("PDT_DANG_KY_HOC_PHAN", "enrollment", {"natural": [st["code"], ccode]},
                         {"enrollment_id": eid})
                if withdrawn:
                    continue
                latent = (6.55 + 1.2 * st["ability"] + 1.05 * course["difficulty"] + effect
                          + 0.08 * (sem["ay"] - 2022) + rng.gauss(0, 0.85)
                          + (1.6 if summer else 0))  # học lại: đã học qua một lần
                mid = clip(round((latent + rng.gauss(0.35, 0.8)) * 4) / 4, 0, 10)
                fin = clip(round((latent + rng.gauss(-0.25, 1.05)) * 4) / 4, 0, 10)
                if rng.random() < 0.02:
                    fin = 0.0  # vắng thi
                total = round(0.4 * mid + 0.6 * fin + 1e-9, 1)
                grade, value = letter(total)
                if not graded_now:
                    fin = total = None
                    grade = value = None
                    if not mid_now:
                        mid = None
                if mid is None and total is None and state == "current" and rng.random() < 0.5:
                    continue  # chưa có bảng điểm
                gid = db.add("enrollment_grade", {"enrollment_id": eid, "midterm_score": mid, "final_score": fin,
                                                  "total_score": total, "grade_value": value, "letter_grade": grade,
                                                  "registration_date": reg}, "enrollment_grade_id")
                db.trace("PDT_KET_QUA_HOC_TAP", "enrollment_grade", {"natural": [st["code"], ccode]},
                         {"enrollment_grade_id": gid})
                if grade == "F" and sem["term"] in ("1", "2"):
                    retakes[(sem["ay"], course["code"])].append(st)

    for (sem_id, code), roster in sorted(plan.items(), key=lambda kv: (sem_by_id[kv[0][0]]["start"], kv[0][1])):
        make_classes(sem_by_id[sem_id], courses[code], list(roster))
        # Học hè: học lại các học phần trượt trong năm học vừa kết thúc
        sem = sem_by_id[sem_id]
        if sem["term"] == "2":
            pass
    # lớp hè
    for (ay, code), lst in sorted(retakes.items()):
        summer = summer_of.get(ay)
        if not summer:
            continue
        roster = [st for st in lst if rng.random() < 0.55]
        if len(roster) >= 8:
            make_classes(summer, courses[code], roster, summer=True)
    # Lớp bị hủy do không đủ sinh viên đăng ký
    used_codes = {r["class_code"] for r in db.rows["class"]}
    for sem in sems:
        if sem["state"] == "future":
            continue
        for _ in range(rng.randint(3, 9)):
            course = rng.choice(list(courses.values()))
            ay_code = f"{str(sem['ay'])[2:]}{str(sem['ay'] + 1)[2:]}"
            ccode = f"{course['code'].replace(' ', '')}-{ay_code}-{sem['term']}-Z{rng.randint(1, 99)}"
            if ccode in used_codes:
                continue
            used_codes.add(ccode)
            cid = db.add("class", {"class_code": ccode, "course_id": course["id"], "semester_id": sem["id"],
                                   "max_capacity": 40, "room": None, "class_status": "CANCELLED"}, "class_id")
            db.trace("PDT_LOP_HOC_PHAN", "class", {"natural": [ccode]}, {"class_id": cid})


# ----------------------------------------------------------------------------- Main
def build():
    sems = build_semesters()
    faculty_ids, courses, majors, programs = build_catalog()
    curricula = build_curricula(courses, programs)
    lecturers_by_fac, employees = build_hr(courses, curricula, programs)
    year_ids, confirmed = build_admissions(programs)
    students = build_students(programs, year_ids, confirmed, lecturers_by_fac)
    for st in students:
        st["year_id"] = year_ids[st["year"]]
    finalize_students(students, sems)
    for row, st in zip(db.rows["student"], students):
        row["admission_year_id"] = st["year_id"]
    build_teaching(students, sems, curricula, courses, lecturers_by_fac)
    return {"sems": sems, "courses": courses, "programs": programs, "curricula": curricula,
            "students": students, "employees": employees, "year_ids": year_ids}


