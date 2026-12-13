"""Lỗi chi tiết của một lần nạp tệp, viết bằng lời thường kèm đề xuất cách sửa.

Nguồn dữ liệu:
- Hồ sơ quarantine của lần làm sạch mới nhất: mỗi dòng bị giữ lại kèm các vấn đề
  (mã lỗi, trường). Tên trường được đổi sang đúng tiêu đề cột trong tệp của nhân viên
  nhờ field_mapping của cấu hình đọc tệp.
- Mã lỗi xử lý của cả lần nạp (khi tệp hỏng trước khi kiểm tra được từng dòng).
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING, Any

from app.modules.ingestion.contracts import failure_explanation

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

MAX_ROWS = 100
MAX_SAMPLE_ROWS = 20

# mã lỗi -> (nhãn ngắn, vì sao bị chặn, đề xuất sửa). "{column}" là tiêu đề cột trong tệp.
ROW_ERRORS: dict[str, tuple[str, str, str]] = {
    "REQUIRED_VALUE_MISSING": (
        "Thiếu giá trị bắt buộc",
        "Ô ở cột {column} đang để trống nhưng đây là thông tin bắt buộc.",
        "Điền giá trị cho cột {column} ở các dòng được liệt kê.",
    ),
    "REQUIRED_SOURCE_FIELD_MISSING": (
        "Thiếu cột bắt buộc",
        "Tệp không có cột {column}.",
        "Thêm cột {column} vào tệp, giữ đúng tên tiêu đề như mẫu.",
    ),
    "REQUIRED_FIELD_MISSING": (
        "Thiếu cột bắt buộc",
        "Tệp không có cột {column}.",
        "Thêm cột {column} vào tệp, giữ đúng tên tiêu đề như mẫu.",
    ),
    "SOURCE_ID_MISSING": (
        "Thiếu mã định danh",
        "Dòng không có mã ở cột {column}, nên hệ thống không biết đây là bản ghi nào.",
        "Điền mã cho cột {column}; mỗi dòng phải có một mã riêng.",
    ),
    "SOURCE_ID_TYPE_ERROR": (
        "Mã định danh sai kiểu",
        "Mã ở cột {column} không đúng dạng hệ thống dùng (ví dụ có chữ trong mã số).",
        "Sửa mã ở cột {column} theo đúng quy ước mã của phòng.",
    ),
    "DUPLICATE_PRIMARY_KEY_CONFLICT": (
        "Trùng mã nhưng nội dung khác nhau",
        "Nhiều dòng dùng cùng một mã ở cột {column} nhưng thông tin khác nhau, "
        "hệ thống không biết dòng nào đúng.",
        "Giữ lại một dòng đúng cho mỗi mã, hoặc sửa mã của các dòng còn lại cho khác nhau.",
    ),
    "IMPORT_CONFLICTING_ROWS": (
        "Trùng mã nhưng nội dung khác nhau",
        "Dòng này dùng cùng mã với một dòng khác trong tệp nhưng giá trị ở cột {column} khác "
        "nhau, nên hệ thống không lưu được tệp vào bảng nghiệp vụ.",
        "Giữ lại một dòng đúng cho mỗi mã, hoặc sửa mã của dòng còn lại cho khác nhau.",
    ),
    "DUPLICATE_KEY_COLLISION": (
        "Trùng mã",
        "Nhiều dòng dùng chung mã ở cột {column}.",
        "Mỗi mã chỉ xuất hiện một lần; xóa dòng thừa hoặc sửa lại mã.",
    ),
    "CANONICAL_KEY_COLLISION": (
        "Trùng mã sau khi chuẩn hóa",
        "Hai mã ở cột {column} chỉ khác nhau về chữ hoa/thường hoặc khoảng trắng nên bị coi là một.",
        "Thống nhất cách viết mã ở cột {column}, hoặc đổi một trong hai mã.",
    ),
    "UNKNOWN_REFERENCE_CODE": (
        "Mã tham chiếu không tồn tại",
        "Giá trị ở cột {column} không có trong danh mục của hệ thống.",
        "Đối chiếu với danh mục và sửa cho đúng mã đã có, hoặc nạp danh mục còn thiếu trước.",
    ),
    "ENTITY_NOT_FOUND": (
        "Không tìm thấy bản ghi liên quan",
        "Giá trị ở cột {column} trỏ tới một bản ghi chưa có trong hệ thống.",
        "Nạp dữ liệu gốc (ví dụ danh sách sinh viên, học phần) trước, rồi nạp lại tệp này.",
    ),
    "REFERENCE_PENDING": (
        "Chờ dữ liệu liên quan",
        "Giá trị ở cột {column} cần một bộ dữ liệu khác được nạp trước.",
        "Nạp bộ dữ liệu liên quan trước rồi nạp lại tệp này.",
    ),
    "ENUM_VALUE_INVALID": (
        "Giá trị không nằm trong danh sách cho phép",
        "Giá trị ở cột {column} không thuộc các lựa chọn hợp lệ.",
        "Chọn một giá trị trong danh sách cho phép của cột {column} (xem tệp mẫu).",
    ),
    "INVALID_ENUM": (
        "Giá trị không nằm trong danh sách cho phép",
        "Giá trị ở cột {column} không thuộc các lựa chọn hợp lệ.",
        "Chọn một giá trị trong danh sách cho phép của cột {column} (xem tệp mẫu).",
    ),
    "AMBIGUOUS_VALUE_MAPPING": (
        "Giá trị có nhiều cách hiểu",
        "Giá trị ở cột {column} khớp với nhiều mục trong danh mục.",
        "Ghi rõ mã thay vì tên ở cột {column}.",
    ),
    "STRING_LENGTH_INVALID": (
        "Nội dung quá dài",
        "Nội dung ở cột {column} dài hơn giới hạn cho phép.",
        "Rút gọn nội dung ở cột {column}.",
    ),
    "STRING_LENGTH_ERROR": (
        "Nội dung quá dài",
        "Nội dung ở cột {column} dài hơn giới hạn cho phép.",
        "Rút gọn nội dung ở cột {column}.",
    ),
    "PATTERN_VALUE_INVALID": (
        "Sai định dạng",
        "Giá trị ở cột {column} không đúng mẫu quy định (ví dụ email, số điện thoại, mã).",
        "Sửa giá trị ở cột {column} theo đúng mẫu như các dòng hợp lệ.",
    ),
    "VALUE_ABOVE_MAXIMUM": (
        "Giá trị lớn hơn mức cho phép",
        "Giá trị ở cột {column} vượt mức tối đa.",
        "Kiểm tra lại số liệu ở cột {column} (ví dụ điểm phải trong thang 0 đến 10).",
    ),
    "VALUE_BELOW_MINIMUM": (
        "Giá trị nhỏ hơn mức cho phép",
        "Giá trị ở cột {column} thấp hơn mức tối thiểu.",
        "Kiểm tra lại số liệu ở cột {column}; không dùng số âm nếu không hợp lệ.",
    ),
    "VALUE_RANGE_ERROR": (
        "Giá trị ngoài khoảng cho phép",
        "Giá trị ở cột {column} nằm ngoài khoảng hợp lệ.",
        "Kiểm tra lại số liệu ở cột {column}.",
    ),
    "BOOLEAN_TOKEN_CONFLICT": (
        "Giá trị Có/Không không rõ",
        "Ô ở cột {column} không xác định được là Có hay Không.",
        "Chỉ dùng một cách ghi thống nhất cho cột {column}, ví dụ Có/Không.",
    ),
    "NULL_TOKEN_CONFLICT": (
        "Ký hiệu ô trống không rõ",
        "Giá trị ở cột {column} vừa giống ký hiệu bỏ trống vừa giống dữ liệu thật.",
        "Để ô trống hẳn nếu không có thông tin, hoặc ghi giá trị cụ thể.",
    ),
    "SOURCE_ROW_WIDTH_MISMATCH": (
        "Dòng bị lệch cột",
        "Dòng có số ô khác với số cột tiêu đề, thường do dấu phẩy hoặc xuống dòng trong ô.",
        "Mở tệp, kiểm tra dòng này có ô nào chứa dấu phẩy, dấu ngoặc kép hoặc xuống dòng.",
    ),
    "SHARED_IDENTITY_MISMATCH": (
        "Mã không khớp giữa các bảng",
        "Mã ở cột {column} không khớp với cùng mã ở trang tính hoặc bộ dữ liệu khác.",
        "Thống nhất mã ở cột {column} giữa các trang tính.",
    ),
}

# Nhóm mã theo tiền tố: lỗi kiểu dữ liệu ngày, số, giờ...
PREFIX_ERRORS: tuple[tuple[str, tuple[str, str, str]], ...] = (
    (
        "DATE_",
        (
            "Ngày không hợp lệ",
            "Giá trị ở cột {column} không đọc được thành ngày, hoặc ngày không tồn tại.",
            "Ghi ngày theo dạng YYYY-MM-DD hoặc dd/mm/yyyy và kiểm tra ngày có thật (ví dụ không có 30/02).",
        ),
    ),
    (
        "EXCEL_",
        (
            "Ngày trong Excel không hợp lệ",
            "Ô ngày ở cột {column} đang lưu dạng số hoặc ngày không tồn tại.",
            "Định dạng ô ở cột {column} là Ngày trong Excel rồi nhập lại.",
        ),
    ),
    (
        "TIMESTAMP_",
        (
            "Thời điểm không hợp lệ",
            "Giá trị ở cột {column} không đọc được thành ngày giờ.",
            "Ghi theo dạng YYYY-MM-DD HH:MM.",
        ),
    ),
    (
        "DECIMAL_",
        (
            "Số thập phân không hợp lệ",
            "Giá trị ở cột {column} không phải số, hoặc sai dấu thập phân / quá nhiều chữ số.",
            "Chỉ ghi số ở cột {column}, dùng một kiểu dấu thập phân thống nhất (ví dụ 7.5).",
        ),
    ),
    (
        "INTEGER_",
        (
            "Số nguyên không hợp lệ",
            "Giá trị ở cột {column} không phải số nguyên.",
            "Chỉ ghi số nguyên ở cột {column}, không kèm chữ hoặc dấu cách.",
        ),
    ),
    (
        "BOOLEAN_",
        (
            "Giá trị Có/Không không hợp lệ",
            "Giá trị ở cột {column} không phải Có/Không.",
            "Dùng Có/Không (hoặc 1/0) ở cột {column}.",
        ),
    ),
    (
        "PATTERN_",
        (
            "Sai định dạng",
            "Giá trị ở cột {column} không đúng mẫu quy định.",
            "Sửa giá trị ở cột {column} theo đúng mẫu như các dòng hợp lệ.",
        ),
    ),
    (
        "DUPLICATE_",
        (
            "Dòng trùng lặp",
            "Dòng trùng với một dòng khác trong tệp.",
            "Xóa dòng trùng hoặc sửa thông tin cho khác nhau.",
        ),
    ),
)

UNKNOWN_ROW_ERROR = (
    "Dữ liệu chưa hợp lệ",
    "Giá trị ở cột {column} không qua được bước kiểm tra (mã {code}).",
    "Đối chiếu dòng này với tệp mẫu; nếu không rõ nguyên nhân, gửi mã lỗi cho quản trị dữ liệu.",
)

# Lỗi của cả lần nạp, ngoài các mã AUTO_PIPELINE_* đã có lời giải thích sẵn.
JOB_ERRORS: dict[str, tuple[str, str]] = {
    "BUSINESS_ROWS_QUARANTINED": (
        "Tệp đã được lưu vào Bronze, nhưng có dòng lỗi nghiệp vụ (giá trị sai, mã tham chiếu "
        "không có, trùng mã) bị giữ lại ở bước kiểm tra Silver nên cả tệp chưa được lưu vào "
        "hệ thống.",
        "Mở yêu cầu sửa lỗi được giao cho bạn, sửa các dòng được liệt kê rồi nộp lại tệp.",
    ),
    "INGESTION_VALIDATING_FAILED": (
        "Tệp không qua được bước kiểm tra cấu trúc (tiêu đề cột, trang tính, định dạng tệp).",
        "Đối chiếu tệp với tệp mẫu của bộ dữ liệu: đúng tên cột, đúng trang tính, lưu dạng .xlsx hoặc .csv.",
    ),
    "IMPORT_FACULTY_REIMPORT_REQUIRED": (
        "Danh mục Khoa đã thay đổi sau khi tệp được tiếp nhận nên tệp không còn khớp.",
        "Tải lại chính tệp này ở trang Nạp dữ liệu để hệ thống đối chiếu với danh mục mới.",
    ),
    "AUTO_PIPELINE_PROCESSING_FAILED": (
        "Bước xử lý tự động bị lỗi giữa chừng, trước khi kiểm tra được từng dòng.",
        "Báo quản trị dữ liệu kiểm tra kèm mã lỗi này, sau đó tải lại tệp.",
    ),
    "IMPORT_CONTRACT_NOT_REGISTERED": (
        "Hệ thống chưa hỗ trợ xử lý bộ dữ liệu này.",
        "Báo quản trị dữ liệu thiết lập bộ dữ liệu trước khi nạp.",
    ),
    "IMPORT_COLUMN_REQUIRED": (
        "Tệp thiếu cột bắt buộc.",
        "Bổ sung cột còn thiếu theo tệp mẫu rồi tải lại tệp.",
    ),
    "IMPORT_REFERENCE_MISSING": (
        "Tệp có mã tham chiếu chưa có trong danh mục (ví dụ mã khoa, mã học phần).",
        "Nạp danh mục còn thiếu trước, rồi tải lại tệp này.",
    ),
    "RESOLUTION_ROWS_MISSING": (
        "Bản sửa thiếu các dòng đúng của tệp gốc.",
        "Gửi lại toàn bộ tệp gốc với các dòng lỗi đã sửa, không chỉ riêng các dòng lỗi.",
    ),
}
UNKNOWN_JOB_ERROR = (
    "Hệ thống không xử lý được tệp này.",
    "Kiểm tra lại tệp theo tệp mẫu; nếu tệp đúng, gửi mã lỗi cho quản trị dữ liệu.",
)


LOCATOR = re.compile(r"^(?:sheet:(?P<sheet>.+):)?(?:row|line):(?P<row>\d+)$")


def source_place(locator: str, position: int) -> tuple[int, str | None]:
    """Số dòng đúng như nhân viên thấy khi mở tệp (kể cả dòng tiêu đề) và tên trang tính."""
    match = LOCATOR.match(locator or "")
    if match is None:
        return position + 1, None
    return int(match["row"]), match["sheet"]


def _row_template(code: str) -> tuple[str, str, str]:
    if code in ROW_ERRORS:
        return ROW_ERRORS[code]
    for prefix, template in PREFIX_ERRORS:
        if code.startswith(prefix):
            return template
    return UNKNOWN_ROW_ERROR


def _column(issue: Mapping[str, Any], columns: Mapping[str, str]) -> str | None:
    fields = issue.get("field") or issue.get("key_fields") or issue.get("fields")
    if isinstance(fields, str):
        fields = [fields]
    if not isinstance(fields, list) or not fields:
        return None
    return ", ".join(columns.get(str(name), str(name)) for name in fields)


def explain_row_issue(issue: Mapping[str, Any], columns: Mapping[str, str]) -> dict[str, Any]:
    """Một vấn đề của một dòng, bằng lời thường."""
    code = str(issue.get("code") or "UNKNOWN")
    column = _column(issue, columns)
    label, reason, suggestion = _row_template(code)
    shown = f"“{column}”" if column else "liên quan"
    return {
        "code": code,
        "column": column,
        "label": label,
        "reason": reason.format(column=shown, code=code),
        "suggestion": suggestion.format(column=shown, code=code),
    }


def explain_job_error(
    code: str | None, stage: str | None = None, *, recovered: bool = False
) -> dict[str, Any] | None:
    """Vì sao cả lần nạp hỏng và nên làm gì."""
    if not code:
        return None
    if code in failure_explanation.REASONS:
        explained = failure_explanation.explain_failure(code, stage, recovered=recovered)
        return {
            "code": code,
            "reason": explained["reason"],
            "suggestion": explained["action"],
            "stage_label": explained["stage_label"],
            "system_fault": explained["system_fault"],
        }
    reason, suggestion = JOB_ERRORS.get(code, UNKNOWN_JOB_ERROR)
    return {
        "code": code,
        "reason": reason,
        "suggestion": suggestion,
        "stage_label": failure_explanation.STAGE_LABELS.get(stage or ""),
        "system_fault": False,
    }


def build_file_errors(
    records: Iterable[Mapping[str, Any]],
    *,
    total_rows: int,
    columns: Mapping[str, str],
    failure: dict[str, Any] | None,
) -> dict[str, Any]:
    """Gom lỗi theo (mã lỗi, cột) để thấy ngay cần sửa gì, kèm danh sách từng dòng."""
    groups: dict[tuple[str, str | None], dict[str, Any]] = {}
    group_rows: dict[tuple[str, str | None], list[int]] = defaultdict(list)
    rows: list[dict[str, Any]] = []
    scanned = 0
    for record in records:
        scanned += 1
        position, sheet = source_place(str(record["locator"]), int(record["record_position"]))
        problems = [
            explain_row_issue(issue, columns)
            for issue in record.get("issues") or []
            if isinstance(issue, dict)
        ]
        for problem in problems:
            key = (problem["code"], problem["column"])
            group = groups.setdefault(key, {**problem, "count": 0})
            group["count"] += 1
            if len(group_rows[key]) < MAX_SAMPLE_ROWS and position not in group_rows[key]:
                group_rows[key].append(position)
        if len(rows) < MAX_ROWS:
            rows.append(
                {
                    "row": position,
                    "sheet": sheet,
                    "locator": record["locator"],
                    "problems": problems,
                }
            )
    ordered = sorted(groups.items(), key=lambda item: (-item[1]["count"], item[0][0]))
    return {
        "failure": failure,
        "total_rows": total_rows,
        "groups": [{**group, "sample_rows": group_rows[key]} for key, group in ordered],
        "rows": rows,
        "rows_truncated": total_rows > len(rows),
        "groups_partial": total_rows > scanned,
    }
