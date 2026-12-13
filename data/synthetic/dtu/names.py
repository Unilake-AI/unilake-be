"""Sinh họ tên, ngày sinh, CCCD, số điện thoại, trường THPT kiểu Việt Nam (dữ liệu giả lập)."""

from __future__ import annotations

import random
import unicodedata
from datetime import date, timedelta

SURNAMES = [
    ("Nguyễn", 31), ("Trần", 11), ("Lê", 9.5), ("Phạm", 7), ("Huỳnh", 4), ("Hoàng", 3),
    ("Phan", 4.5), ("Võ", 4), ("Vũ", 2), ("Đặng", 2), ("Bùi", 2), ("Đỗ", 1.4), ("Hồ", 1.6),
    ("Ngô", 1.3), ("Dương", 1), ("Lý", 0.5), ("Trương", 1.2), ("Đinh", 0.9), ("Lâm", 0.5),
    ("Mai", 0.6), ("Tô", 0.3), ("Hà", 0.5), ("Cao", 0.5), ("Lương", 0.4), ("Châu", 0.3),
    ("Thái", 0.3), ("Tạ", 0.2), ("Phùng", 0.2), ("Kiều", 0.15), ("Đoàn", 0.6), ("Văn", 0.2),
    ("Nguyễn Phước", 0.1), ("Tôn Nữ", 0.08), ("Lưu", 0.3), ("Trịnh", 0.4), ("Đàm", 0.1),
]
MIDDLE_M = ["Văn", "Hữu", "Đức", "Minh", "Quốc", "Thanh", "Công", "Gia", "Hoàng", "Anh", "Đình",
            "Xuân", "Ngọc", "Quang", "Tuấn", "Trung", "Nhật", "Bảo", "Thành", "Tấn", "Phước", "Duy",
            "Viết", "Trọng", "Khắc", "Như", "Hải", "Thế"]
MIDDLE_F = ["Thị", "Ngọc", "Thu", "Thanh", "Minh", "Kim", "Mỹ", "Bảo", "Khánh", "Phương", "Hoài",
            "Thùy", "Diệu", "Như", "Quỳnh", "Hồng", "Thảo", "Lan", "Tường", "Uyên", "Cẩm", "Bích",
            "Hà", "Ánh", "Yến", "Gia", "Tuệ"]
GIVEN_M = ["An", "Bảo", "Bình", "Cường", "Dũng", "Duy", "Đạt", "Định", "Hải", "Hiếu", "Hoàng",
           "Huy", "Hùng", "Hưng", "Khang", "Khánh", "Khoa", "Kiên", "Long", "Lộc", "Lực", "Minh",
           "Nam", "Nghĩa", "Nhân", "Nhật", "Phát", "Phong", "Phúc", "Phước", "Quân", "Quang",
           "Quốc", "Sơn", "Tài", "Tâm", "Thắng", "Thành", "Thịnh", "Thiện", "Tiến", "Toàn", "Trí",
           "Triết", "Trung", "Trường", "Tuấn", "Tùng", "Việt", "Vinh", "Vũ", "Vương", "Hào",
           "Kha", "Đông", "Hòa", "Luân", "Nguyên", "Thái", "Tín", "Bách", "Danh", "Hậu", "Lâm"]
GIVEN_F = ["Anh", "Châu", "Chi", "Diệp", "Dung", "Duyên", "Giang", "Hà", "Hạnh", "Hằng", "Hiền",
           "Hoa", "Huyền", "Hương", "Lan", "Linh", "Loan", "Ly", "Mai", "My", "Nga", "Ngân",
           "Nhi", "Nhung", "Oanh", "Phương", "Quyên", "Quỳnh", "Tâm", "Thảo", "Thư", "Trang",
           "Trâm", "Uyên", "Vân", "Vy", "Yến", "Xuân", "Thủy", "Hân", "Khuê", "Ngọc", "Như",
           "Tiên", "Trinh", "Thy", "Kiều", "Diễm", "Hồng", "Liên", "Mơ", "Nhàn", "Sương", "Thùy"]

# Tỉnh của thí sinh (ĐH Duy Tân - Đà Nẵng): (tên trước 7/2025, tên sau sáp nhập, mã CCCD, trọng số)
PROVINCES = [
    ("Đà Nẵng", "Đà Nẵng", "048", 22), ("Quảng Nam", "Đà Nẵng", "049", 16),
    ("Quảng Ngãi", "Quảng Ngãi", "051", 9), ("Kon Tum", "Quảng Ngãi", "062", 3),
    ("Thừa Thiên Huế", "Huế", "046", 6), ("Quảng Trị", "Quảng Trị", "045", 4),
    ("Quảng Bình", "Quảng Trị", "044", 5), ("Bình Định", "Gia Lai", "052", 5),
    ("Gia Lai", "Gia Lai", "064", 4), ("Đắk Lắk", "Đắk Lắk", "066", 5),
    ("Phú Yên", "Đắk Lắk", "054", 2), ("Đắk Nông", "Lâm Đồng", "067", 1.5),
    ("Lâm Đồng", "Lâm Đồng", "068", 1), ("Khánh Hòa", "Khánh Hòa", "056", 2),
    ("Nghệ An", "Nghệ An", "040", 4), ("Hà Tĩnh", "Hà Tĩnh", "042", 4),
    ("Thanh Hóa", "Thanh Hóa", "038", 2), ("TP. Hồ Chí Minh", "TP. Hồ Chí Minh", "079", 1.5),
    ("Hà Nội", "Hà Nội", "001", 1), ("Bình Thuận", "Lâm Đồng", "060", 0.6),
]
CHUYEN = {
    "Đà Nẵng": ["THPT chuyên Lê Quý Đôn", "THPT Phan Châu Trinh", "THPT Hoàng Hoa Thám",
                "THPT Thái Phiên", "THPT Nguyễn Hiền", "THPT Ngũ Hành Sơn", "THPT Hòa Vang",
                "THPT Nguyễn Thượng Hiền", "THPT Thanh Khê", "THPT Tôn Thất Tùng", "THPT Cẩm Lệ",
                "THPT Liên Chiểu", "THPT Sơn Trà", "THPT Ông Ích Khiêm", "THPT Phạm Phú Thứ"],
    "Quảng Nam": ["THPT chuyên Nguyễn Bỉnh Khiêm", "THPT Trần Cao Vân", "THPT Sào Nam",
                  "THPT Nguyễn Duy Hiệu", "THPT Hoàng Diệu", "THPT Trần Quý Cáp",
                  "THPT Phạm Phú Thứ", "THPT Lý Tự Trọng", "THPT Huỳnh Ngọc Huệ", "THPT Nông Sơn"],
    "Quảng Ngãi": ["THPT chuyên Lê Khiết", "THPT Trần Quốc Tuấn", "THPT Sơn Mỹ", "THPT Bình Sơn"],
    "Thừa Thiên Huế": ["THPT chuyên Quốc Học", "THPT Hai Bà Trưng", "THPT Gia Hội", "THPT Cao Thắng"],
    "Quảng Trị": ["THPT chuyên Lê Quý Đôn", "THPT Đông Hà", "THPT Triệu Phong"],
    "Quảng Bình": ["THPT chuyên Võ Nguyên Giáp", "THPT Đồng Hới", "THPT Lệ Thủy"],
    "Bình Định": ["THPT chuyên Lê Quý Đôn", "THPT Quốc Học Quy Nhơn", "THPT Trưng Vương"],
    "Gia Lai": ["THPT chuyên Hùng Vương", "THPT Pleiku", "THPT Phan Bội Châu"],
    "Kon Tum": ["THPT chuyên Nguyễn Tất Thành", "THPT Kon Tum", "THPT Duy Tân"],
    "Đắk Lắk": ["THPT chuyên Nguyễn Du", "THPT Buôn Ma Thuột", "THPT Chu Văn An"],
    "Phú Yên": ["THPT chuyên Lương Văn Chánh", "THPT Nguyễn Huệ"],
    "Nghệ An": ["THPT chuyên Phan Bội Châu", "THPT Huỳnh Thúc Kháng", "THPT Hà Huy Tập"],
    "Hà Tĩnh": ["THPT chuyên Hà Tĩnh", "THPT Phan Đình Phùng", "THPT Nghèn"],
    "Thanh Hóa": ["THPT chuyên Lam Sơn", "THPT Đào Duy Từ"],
    "Khánh Hòa": ["THPT chuyên Lê Quý Đôn", "THPT Lý Tự Trọng"],
}
COMMON_SCHOOLS = ["THPT Trần Phú", "THPT Nguyễn Huệ", "THPT Lê Lợi", "THPT Phan Bội Châu",
                  "THPT Nguyễn Du", "THPT Lý Tự Trọng", "THPT Trần Hưng Đạo", "THPT Quang Trung",
                  "THPT Nguyễn Trãi", "THPT Lê Hồng Phong", "THPT Chu Văn An", "THPT Trần Quốc Toản",
                  "THPT Nguyễn Văn Trỗi", "THPT Hùng Vương", "THPT Ngô Quyền", "THPT Võ Thị Sáu"]


def strip_accents(text: str) -> str:
    text = text.replace("Đ", "D").replace("đ", "d")
    return "".join(c for c in unicodedata.normalize("NFD", text) if unicodedata.category(c) != "Mn")


class People:
    def __init__(self, rng: random.Random):
        self.rng = rng
        self._sn = [s for s, _ in SURNAMES]
        self._sw = [w for _, w in SURNAMES]
        self._pw = [p[3] for p in PROVINCES]
        self._national_ids: set[str] = set()
        self._phones: set[str] = set()

    def gender(self, female_share: float = 0.5) -> str:
        return "Female" if self.rng.random() < female_share else "Male"

    def name(self, gender: str) -> str:
        r = self.rng
        surname = r.choices(self._sn, self._sw)[0]
        if gender == "Female":
            middle = r.choice(MIDDLE_F) if r.random() < 0.85 else "Thị"
            given = r.choice(GIVEN_F)
            if r.random() < 0.12:
                middle = f"{r.choice(MIDDLE_F)} {middle}" if middle != "Thị" else middle
        else:
            middle = r.choice(MIDDLE_M)
            given = r.choice(GIVEN_M)
        if middle.endswith(given):
            given = r.choice(GIVEN_F if gender == "Female" else GIVEN_M)
        return f"{surname} {middle} {given}"

    def birth(self, year: int) -> date:
        return date(year, 1, 1) + timedelta(days=self.rng.randrange(365))

    def province(self) -> tuple[str, str, str]:
        p = self.rng.choices(PROVINCES, self._pw)[0]
        return p[0], p[1], p[2]

    def national_id(self, code: str, gender: str, born: date) -> str:
        century = (2 if born.year >= 2000 else 0) + (1 if gender == "Female" else 0)
        while True:
            value = f"{code}{century}{born.year % 100:02d}{self.rng.randrange(10**6):06d}"
            if value not in self._national_ids:
                self._national_ids.add(value)
                return value

    def phone(self) -> str:
        while True:
            value = self.rng.choice(["09", "03", "07", "08", "05"]) + f"{self.rng.randrange(10**8):08d}"
            if value not in self._phones:
                self._phones.add(value)
                return value

    def school(self, old_province: str) -> str:
        options = CHUYEN.get(old_province, [])
        if options and self.rng.random() < 0.55:
            return self.rng.choice(options)
        return self.rng.choice(COMMON_SCHOOLS)

    @staticmethod
    def login(full_name: str) -> str:
        parts = strip_accents(full_name).lower().split()
        return parts[-1] + "".join(p[0] for p in parts[:-1])
