"""Danh mục khoa, ngành, chương trình mô phỏng Đại học Duy Tân.

Học phần (mã môn, tên môn, khoa chủ trì) lấy từ lịch thi KTHP học kỳ I năm học 2026-2027
của ĐH Duy Tân (file dtu_courses_hk1_2026_2027.json, trích từ
files01.duytan.edu.vn/svruploads/is-duytan/...lichthikthphki20262027tuan1920dukien.xlsx).
Mã ngành theo danh mục ngành đào tạo cấp IV của Bộ GD&ĐT.
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Khoa: mã khoa -> (tên khoa, các "Khoa chủ trì" trong lịch thi thuộc khoa này)
FACULTIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "CNTT": ("Khoa Công nghệ Thông tin", ("CNTT",)),
    "KHMT": ("Khoa Khoa học Máy tính", ("KHMT",)),
    "KTMMT": ("Khoa Kỹ thuật Mạng máy tính & Truyền thông", ("KTMMT & TT",)),
    "DDT": ("Khoa Điện - Điện tử", ("Điện - Điện Tử",)),
    "CK": ("Khoa Cơ khí", ("Cơ Khí",)),
    "XD": ("Khoa Xây dựng", ("Xây Dựng",)),
    "KTR": ("Khoa Kiến trúc", ("Kiến Trúc",)),
    "MTKHTN": ("Khoa Môi trường & Khoa học Tự nhiên", ("MT & KHTN",)),
    "QTKD": ("Khoa Quản trị Kinh doanh", ("QTKD", "Quản Lý Nam Khuê")),
    "MKT": ("Khoa Marketing", ("Marketing",)),
    "KTOAN": ("Khoa Kế toán", ("Kế Toán",)),
    "KTTC": ("Khoa Kinh tế - Tài chính", ("Kinh tế - Tài chính",)),
    "DL": ("Trường Du lịch", ("Trường Du Lịch",)),
    "LUAT": ("Khoa Luật", ("Luật",)),
    "KHXHNV": ("Khoa Khoa học Xã hội & Nhân văn", ("KHXH & NV",)),
    "QHQT": ("Khoa Quan hệ Quốc tế & Quan hệ Công chúng", ("QHQT & QHCC",)),
    "TA": ("Khoa Tiếng Anh", ("Tiếng Anh", "TT Ngoại Ngữ")),
    "TTQ": ("Khoa Tiếng Trung", ("Tiếng Trung",)),
    "THQ": ("Khoa Tiếng Hàn", ("Tiếng Hàn",)),
    "TNB": ("Khoa Tiếng Nhật", ("Tiếng Nhật", "Viện KT & CN Việt - Nhật")),
    "Y": ("Khoa Y", ("Y", "TTTH Mô phỏng Y khoa")),
    "DUOC": ("Khoa Dược", ("Dược",)),
    "RHM": ("Khoa Răng - Hàm - Mặt", ("Răng - Hàm - Mặt",)),
    "DD": ("Khoa Điều dưỡng", ("Điều Dưỡng",)),
    "KTYH": ("Khoa Kỹ thuật Y học", ("Kỹ Thuật Y Học",)),
    "MTUD": ("Khoa Mỹ thuật Ứng dụng", ("Mỹ thuật Ứng dụng",)),
    "NT": ("Khoa Nghệ thuật", ("Nghệ Thuật",)),
    "DTQT": ("Khoa Đào tạo Quốc tế", ("Đào Tạo Quốc Tế", "ADP")),
}

# Ngành: (mã ngành, tên ngành, mã khoa, bậc, số năm, học phí/tín chỉ (VND), chỉ tiêu tương đối,
#         tiền tố học phần chuyên ngành, chương trình quốc tế kèm theo)
MAJORS: list[tuple[str, str, str, str, float, int, int, tuple[str, ...], tuple[str, ...]]] = [
    ("7480201", "Công nghệ thông tin", "CNTT", "Bachelor", 4, 1_050_000, 10, ("CS", "IS", "SE", "MTH"), ("CMU",)),
    ("7480103", "Kỹ thuật phần mềm", "CNTT", "Engineer", 4.5, 1_100_000, 9, ("SE", "CS", "IS"), ("CMU",)),
    ("7480104", "Hệ thống thông tin", "CNTT", "Bachelor", 4, 1_000_000, 4, ("IS", "CS"), ("CMU",)),
    ("7480101", "Khoa học máy tính", "KHMT", "Bachelor", 4, 1_050_000, 5, ("DS", "CS", "MTH", "STA"), ()),
    ("7460108", "Khoa học dữ liệu", "KHMT", "Bachelor", 4, 1_100_000, 4, ("DS", "STA", "CS", "MTH"), ()),
    ("7480107", "Trí tuệ nhân tạo", "KHMT", "Engineer", 4.5, 1_150_000, 4, ("DS", "CS", "MTH"), ()),
    ("7480102", "Mạng máy tính và truyền thông dữ liệu", "KTMMT", "Engineer", 4.5, 1_000_000, 4, ("CS", "CR", "EE"), ()),
    ("7480202", "An toàn thông tin", "KTMMT", "Engineer", 4.5, 1_100_000, 4, ("CS", "CR", "IS"), ()),
    ("7510301", "Công nghệ kỹ thuật điện, điện tử", "DDT", "Engineer", 4.5, 950_000, 4, ("EE", "CR", "MTH", "PHY"), ("PNU",)),
    ("7520207", "Kỹ thuật điện tử - viễn thông", "DDT", "Engineer", 4.5, 950_000, 3, ("EE", "CR", "PHY"), ()),
    ("7520216", "Kỹ thuật điều khiển và tự động hóa", "DDT", "Engineer", 4.5, 980_000, 3, ("EE", "MEC", "CR"), ()),
    ("7510205", "Công nghệ kỹ thuật ô tô", "CK", "Engineer", 4.5, 1_000_000, 6, ("AET", "MEC", "MMT"), ()),
    ("7520103", "Kỹ thuật cơ khí", "CK", "Engineer", 4.5, 950_000, 3, ("MEC", "MMT", "IE", "MET"), ("CSU",)),
    ("7510203", "Công nghệ kỹ thuật cơ điện tử", "CK", "Engineer", 4.5, 980_000, 3, ("MMT", "MEC", "EE", "ID"), ()),
    ("7580201", "Kỹ thuật xây dựng", "XD", "Engineer", 4.5, 950_000, 4, ("CIE", "MEC", "ARC"), ("CSU",)),
    ("7580205", "Kỹ thuật xây dựng công trình giao thông", "XD", "Engineer", 4.5, 920_000, 2, ("CIE", "MEC"), ()),
    ("7580302", "Quản lý xây dựng", "XD", "Bachelor", 4, 920_000, 2, ("CIE", "LAW", "MGT"), ()),
    ("7580101", "Kiến trúc", "KTR", "Architect", 5, 1_000_000, 3, ("ARC", "ITD", "AHI"), ("CSU",)),
    ("7580108", "Thiết kế nội thất", "KTR", "Bachelor", 4, 980_000, 2, ("ITD", "ARC", "ART"), ()),
    ("7510406", "Công nghệ kỹ thuật môi trường", "MTKHTN", "Engineer", 4.5, 900_000, 2, ("EVR", "CHE", "BIO"), ()),
    ("7540101", "Công nghệ thực phẩm", "MTKHTN", "Engineer", 4.5, 920_000, 2, ("FSE", "CHE", "BIO"), ()),
    ("7850101", "Quản lý tài nguyên và môi trường", "MTKHTN", "Bachelor", 4, 880_000, 2, ("EVR", "STA", "GEO"), ()),
    ("7340101", "Quản trị kinh doanh", "QTKD", "Bachelor", 4, 1_000_000, 10, ("MGT", "ECO", "OB", "HRM"), ("PSU",)),
    ("7340120", "Kinh doanh quốc tế", "QTKD", "Bachelor", 4, 1_020_000, 4, ("IB", "ECO", "MGT", "SCM"), ()),
    ("7340404", "Quản trị nhân lực", "QTKD", "Bachelor", 4, 980_000, 3, ("HRM", "MGT", "OB"), ()),
    ("7510605", "Logistics và quản lý chuỗi cung ứng", "QTKD", "Bachelor", 4, 1_050_000, 6, ("SCM-A", "SCM", "MGO", "ECO"), ()),
    ("7340115", "Marketing", "MKT", "Bachelor", 4, 1_020_000, 7, ("MKT", "MGO", "IS"), ("PSU",)),
    ("7340122", "Thương mại điện tử", "MKT", "Bachelor", 4, 1_050_000, 4, ("IS", "MKT", "MGO"), ()),
    ("7340301", "Kế toán", "KTOAN", "Bachelor", 4, 950_000, 6, ("ACC", "AUD", "FST", "FIN"), ("PSU",)),
    ("7340302", "Kiểm toán", "KTOAN", "Bachelor", 4, 980_000, 3, ("AUD", "ACC", "FIN"), ()),
    ("7340201", "Tài chính - Ngân hàng", "KTTC", "Bachelor", 4, 980_000, 6, ("FIN", "BNK", "ACC", "STA"), ("PSU",)),
    ("7310101", "Kinh tế", "KTTC", "Bachelor", 4, 920_000, 2, ("ECO", "FIN", "STA"), ()),
    ("7810103", "Quản trị dịch vụ du lịch và lữ hành", "DL", "Bachelor", 4, 980_000, 8, ("TOU", "EVT", "HOS"), ("PSU",)),
    ("7810201", "Quản trị khách sạn", "DL", "Bachelor", 4, 1_000_000, 8, ("HOS", "TOU", "CSN"), ("PSU",)),
    ("7810202", "Quản trị nhà hàng và dịch vụ ăn uống", "DL", "Bachelor", 4, 980_000, 3, ("HOS", "TOU", "EVT"), ()),
    ("7380101", "Luật", "LUAT", "Bachelor", 4, 900_000, 5, ("LAW", "HIS"), ()),
    ("7380107", "Luật kinh tế", "LUAT", "Bachelor", 4, 950_000, 6, ("LAW", "ECO"), ()),
    ("7229030", "Văn học", "KHXHNV", "Bachelor", 4, 800_000, 1, ("LIT", "CUL", "LIN"), ()),
    ("7320104", "Truyền thông đa phương tiện", "KHXHNV", "Bachelor", 4, 1_000_000, 6, ("COM", "JOU", "ART"), ()),
    ("7320101", "Báo chí", "KHXHNV", "Bachelor", 4, 900_000, 2, ("JOU", "COM", "LIT"), ()),
    ("7310630", "Việt Nam học", "KHXHNV", "Bachelor", 4, 820_000, 1, ("CUL", "HIS", "LIT", "TOU"), ()),
    ("7310206", "Quan hệ quốc tế", "QHQT", "Bachelor", 4, 920_000, 2, ("INR", "HIS", "POS"), ()),
    ("7320108", "Quan hệ công chúng", "QHQT", "Bachelor", 4, 980_000, 4, ("COM", "JOU", "MKT"), ()),
    ("7310401", "Tâm lý học", "QHQT", "Bachelor", 4, 900_000, 2, ("PSY", "SOC", "APY"), ()),
    ("7220201", "Ngôn ngữ Anh", "TA", "Bachelor", 4, 920_000, 8, ("ENG",), ()),
    ("7220204", "Ngôn ngữ Trung Quốc", "TTQ", "Bachelor", 4, 920_000, 6, ("CHI",), ()),
    ("7220210", "Ngôn ngữ Hàn Quốc", "THQ", "Bachelor", 4, 920_000, 5, ("KOR",), ()),
    ("7220209", "Ngôn ngữ Nhật", "TNB", "Bachelor", 4, 920_000, 4, ("JAP",), ()),
    ("7720101", "Y khoa", "Y", "Doctor", 6, 2_300_000, 4, ("IMD", "ANA", "SUR", "MED", "PTH", "MIB", "MCH", "BIO", "PTY", "SPM"), ()),
    ("7720201", "Dược học", "DUOC", "Pharmacist", 5, 1_700_000, 4, ("PHM", "PHC", "PMY", "CHE", "MCC", "NTR"), ()),
    ("7720501", "Răng - Hàm - Mặt", "RHM", "Doctor", 6, 2_500_000, 2, ("DEN", "ANA", "PTH", "SPM"), ()),
    ("7720301", "Điều dưỡng", "DD", "Bachelor", 4, 1_150_000, 3, ("MED", "BIO", "ANA", "NTR", "MGT"), ()),
    ("7720601", "Kỹ thuật xét nghiệm y học", "KTYH", "Bachelor", 4, 1_200_000, 2, ("BIO", "MIB", "MED"), ()),
    ("7720602", "Kỹ thuật hình ảnh y học", "KTYH", "Bachelor", 4, 1_200_000, 1, ("BME", "MED", "PHY"), ()),
    ("7210403", "Thiết kế đồ họa", "MTUD", "Bachelor", 4, 1_000_000, 4, ("ART", "FSH", "AHI"), ()),
    ("7210404", "Thiết kế thời trang", "MTUD", "Bachelor", 4, 1_000_000, 2, ("FSH", "ART", "HIS"), ()),
    ("7210205", "Thanh nhạc", "NT", "Bachelor", 4, 950_000, 1, ("MUS", "AHI", "AES"), ()),
]

# Chương trình quốc tế: hậu tố -> (tên hiển thị, hệ số học phí, tiền tố học phần đối tác)
INTERNATIONAL = {
    "CMU": ("Chuẩn CMU (Carnegie Mellon)", 1.45, ("CMU-CS", "CMU-SE", "CMU-IS", "IS-CS", "DTE-CS")),
    "PSU": ("Chuẩn PSU (Penn State)", 1.4, ("PSU-ACC", "PSU-FIN", "PSU-MGT", "PSU-ECO", "PSU-MKT", "PSU-HRM", "PSU-AUD", "PSU-HOS", "PSU-TOU", "PSU-ENG")),
    "CSU": ("Chuẩn CSU (Cal State)", 1.35, ("CSU-ARC", "CSU-MEC", "CSU-CIE", "CSU-CHE")),
    "PNU": ("Chuẩn PNU (Purdue Northwest)", 1.35, ("PNU-EE", "PNU-CR", "PNU-CS", "PNU-IE", "PNU-MEC", "PNU-HYD")),
}

# Học phần đại cương mọi ngành đều học (theo thứ tự học kỳ gợi ý)
GENERAL_COURSES = [
    ("PHI 150", 1), ("CS 201", 1), ("ENG 116", 1), ("ENG 117", 1),
    ("POS 151", 2), ("ENG 118", 2), ("ENG 119", 2), ("LAW 201", 2),
    ("ENG 166", 3), ("ENG 167", 3), ("POS 351", 3),
    ("ENG 168", 4), ("ENG 169", 4), ("HIS 362", 4),
    ("POS 361", 5),
]

# Học phần cơ sở khối ngành (thêm vào chương trình theo khoa)
BLOCK_COURSES = {
    "tech": [("MTH 103", 1), ("MTH 104", 2), ("PHY 101", 1), ("PHY 102", 2), ("MTH 254", 3), ("STA 151", 3)],
    "biz": [("MTH 101", 1), ("ECO 151", 1), ("ECO 152", 2), ("MGT 201", 2), ("ACC 201", 3), ("STA 151", 3), ("MKT 251", 3)],
    "health": [("MTH 135", 1), ("BIO 101", 1), ("CHE 101", 1), ("ENG 135", 2), ("ENG 235", 3), ("ENG 236", 4)],
    "social": [("PHI 306", 2), ("HIS 161", 1), ("SOC 151", 2), ("COM 201", 2)],
    "lang": [("HIS 161", 1), ("CUL 251", 3), ("LIN 201", 2)],
    "art": [("AHI 201", 1), ("ART 101", 1)],
}
FACULTY_BLOCK = {
    "CNTT": "tech", "KHMT": "tech", "KTMMT": "tech", "DDT": "tech", "CK": "tech", "XD": "tech",
    "KTR": "art", "MTKHTN": "tech", "QTKD": "biz", "MKT": "biz", "KTOAN": "biz", "KTTC": "biz",
    "DL": "biz", "LUAT": "social", "KHXHNV": "social", "QHQT": "social", "TA": "lang",
    "TTQ": "lang", "THQ": "lang", "TNB": "lang", "Y": "health", "DUOC": "health", "RHM": "health",
    "DD": "health", "KTYH": "health", "MTUD": "art", "NT": "art",
}

# Học phần bổ sung (không có trong lịch thi HK1 nhưng có trong khung chương trình phổ biến)
EXTRA_COURSES = [
    ("STA 151", "Lý Thuyết Xác Suất & Thống Kê Toán", "MT & KHTN", 3),
    ("ECO 151", "Kinh Tế Vi Mô", "QTKD", 3),
    ("ECO 152", "Kinh Tế Vĩ Mô", "QTKD", 3),
    ("MKT 251", "Tiếp Thị Căn Bản", "Marketing", 3),
    ("BIO 101", "Sinh Học Đại Cương", "MT & KHTN", 3),
    ("CHE 101", "Hóa Học Đại Cương", "MT & KHTN", 3),
    ("SOC 151", "Xã Hội Học Đại Cương", "KHXH & NV", 2),
    ("CUL 251", "Cơ Sở Văn Hóa Việt Nam", "KHXH & NV", 2),
    ("LIN 201", "Dẫn Luận Ngôn Ngữ Học", "KHXH & NV", 2),
    ("AHI 201", "Lịch Sử Mỹ Thuật", "Mỹ thuật Ứng dụng", 2),
    ("ART 101", "Hình Họa Cơ Bản", "Mỹ thuật Ứng dụng", 3),
    ("CS 100", "Giới Thiệu về Khoa Học Máy Tính", "CNTT", 2),
    ("CS 414", "Lập Trình Winforms: VB.NET / C#.NET", "CNTT", 3),
    ("CS 464", "Lập Trình Ứng Dụng cho các Thiết Bị Di Động", "CNTT", 3),
    ("CS 447", "Đồ Án CDIO", "CNTT", 2),
    ("CS 497", "Thực Tập Tốt Nghiệp", "CNTT", 3),
    ("MGT 497", "Thực Tập Tốt Nghiệp", "QTKD", 3),
    ("DTE 102", "Hướng Nghiệp 1", "CNTT", 1),
    ("DTE 201", "Đạo Đức trong Công Việc", "KHXH & NV", 2),
]


def load_courses() -> list[dict]:
    rows = json.loads((HERE / "dtu_courses_hk1_2026_2027.json").read_text(encoding="utf-8"))
    seen = {row["code"] for row in rows}
    for code, name, unit, credits in EXTRA_COURSES:
        if code not in seen:
            rows.append({"code": code, "name": name, "unit": unit, "credits": credits})
    return rows


def unit_faculty() -> dict[str, str]:
    return {unit: code for code, (_, units) in FACULTIES.items() for unit in units}


# Phòng học theo 3 cơ sở trong lịch thi
ROOMS = (
    [f"{b}.{r} - Hòa Khánh Nam" for b, rs in {
        "E": (204, 205, 301, 304, 401, 402, 404, 405, 501, 504),
        "F": (108, 112, 201, 205, 210, 211, 404, 405, 501, 502, 503, 504, 505, 508, 509, 510, 511, 512),
        "G": (208, 209, 211, 214, 216, 301, 302, 303, 304, 305, 308, 309, 311, 314, 316, 401, 402,
              403, 404, 405, 408, 409, 411, 414, 416, 501, 502, 503, 504, 508, 509, 511, 514),
    }.items() for r in rs]
    + [f"{r} - 254 Nguyễn Văn Linh" for r in (
        "213", "214", "313", "314", "401", "407", "408", "414", "503", "703", "801A", "801B",
        "802", "803", "901A", "901B", "902", "903", "1001A", "1001B")]
    + [f"{r} - K7/25 Quang Trung" for r in ("304", "307", "310", "403", "404", "411", "503", "510")]
)
