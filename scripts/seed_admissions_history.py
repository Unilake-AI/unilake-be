"""Seed dữ liệu tuyển sinh MẪU cho 2024-2025, 2025-2026 và năm đang xét 2026-2027 vào DB local.

Chỉ dùng cho môi trường phát triển, để trang tổng quan tuyển sinh có năm trước để so sánh.
Bản ghi được gắn lineage như dữ liệu đã xuất bản của nguồn "UPLOAD_ADMISSIONS" (dataset 1),
nên trưởng phòng Tuyển sinh thấy chúng trên dashboard. Mọi bản ghi mẫu có mã bắt đầu "SEED-".

    PYTHONPATH=. .venv/bin/python scripts/seed_admissions_history.py          # seed
    PYTHONPATH=. .venv/bin/python scripts/seed_admissions_history.py --remove # gỡ
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
from datetime import date, timedelta

from sqlalchemy import text

from app.infra.db.session import async_session_factory

DATASET_ID = 1
YEARS = [
    # nhãn năm, ngày mở hồ sơ, số ngày nhận hồ sơ, số hồ sơ, tỷ lệ trúng tuyển, tỷ lệ xác nhận,
    # tỷ lệ hồ sơ đã có kết quả, tỷ lệ thí sinh trúng tuyển đã trả lời
    ("2024-2025", date(2024, 4, 15), 100, 140, 0.58, 0.72, 1.0, 1.0),
    ("2025-2026", date(2025, 4, 15), 100, 175, 0.62, 0.78, 1.0, 1.0),
    # Năm đang xét: hồ sơ nộp muộn nhất chưa có kết quả, một phần thí sinh chưa trả lời.
    ("2026-2027", date(2026, 4, 15), 100, 160, 0.6, 0.85, 0.85, 0.7),
]
SEED_METHOD = ("SEED-HB", "Xét học bạ THPT", 30)
SEED_EMAIL = "seed-%@example.test"
# Tỉnh của thí sinh mẫu, kèm trọng số để có tỉnh nhiều tỉnh ít như thực tế.
PROVINCES = [
    ("TP. Hồ Chí Minh", 30),
    ("Đồng Nai", 12),
    ("Bình Dương", 11),
    ("Long An", 8),
    ("Tây Ninh", 6),
    ("Bà Rịa - Vũng Tàu", 6),
    ("Tiền Giang", 5),
    ("Đắk Lắk", 5),
    ("Lâm Đồng", 4),
    ("Khánh Hòa", 4),
    ("Cần Thơ", 4),
    ("Bình Thuận", 3),
]


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


async def identity(db, namespace, job_id, entity, source_key, target_key):
    await db.execute(
        text(
            """
            INSERT INTO app.gold_record_identity
                (namespace, entity, source_key, target_key, target_fingerprint, last_gold_job_id)
            VALUES (:ns, :entity, :sk, CAST(:tk AS jsonb), :fp, :job)
            ON CONFLICT (namespace, entity, source_key) DO NOTHING
            """
        ),
        {
            "ns": namespace,
            "entity": entity,
            "sk": source_key,
            "tk": json.dumps(target_key),
            "fp": fingerprint(target_key),
            "job": job_id,
        },
    )


async def remove(db) -> None:
    await db.execute(text("DELETE FROM app.gold_record_identity WHERE source_key LIKE '%SEED-%'"))
    # Trigger audit_admission_change ghi sự kiện cho mỗi hồ sơ: xóa sự kiện trước.
    for child in ("admission_event", "admission_correction"):
        await db.execute(
            text(
                f"""
                DELETE FROM app.{child} WHERE admission_id IN (
                    SELECT a.admission_id FROM app.admission a
                    JOIN app.applicant p USING (applicant_id) WHERE p.email LIKE :email)
                """
            ),
            {"email": SEED_EMAIL},
        )
    await db.execute(
        text(
            """
            DELETE FROM app.admission WHERE applicant_id IN
                (SELECT applicant_id FROM app.applicant WHERE email LIKE :email)
            """
        ),
        {"email": SEED_EMAIL},
    )
    await db.execute(
        text("DELETE FROM app.applicant WHERE email LIKE :email"), {"email": SEED_EMAIL}
    )
    await db.execute(
        text(
            """
            DELETE FROM app.admission_year y WHERE y.year_label = ANY(:labels)
              AND NOT EXISTS (SELECT 1 FROM app.admission a
                              WHERE a.admission_year_id = y.admission_year_id)
            """
        ),
        {"labels": [year[0] for year in YEARS]},
    )
    await db.execute(
        text("DELETE FROM app.admission_method WHERE method_code = :code"),
        {"code": SEED_METHOD[0]},
    )


def application_dates(rng: random.Random, opened: date, days: int, count: int) -> list[date]:
    # Hồ sơ dồn về cuối đợt như thực tế: mật độ tăng dần theo thời gian.
    return sorted(opened + timedelta(days=int(days * rng.random() ** 0.6)) for _ in range(count))


async def seed(db) -> None:
    namespace, job_id = (
        await db.execute(
            text(
                """
                SELECT CAST(d.source_system_id AS text), g.job_id
                FROM app.dataset d JOIN app.gold_job g ON g.dataset_id = d.dataset_id
                WHERE d.dataset_id = :ds AND g.status = 'SUCCEEDED'
                ORDER BY g.finished_at DESC NULLS LAST LIMIT 1
                """
            ),
            {"ds": DATASET_ID},
        )
    ).one()
    programs = (
        await db.execute(
            text(
                """
                SELECT DISTINCT p.program_id, p.program_code
                FROM app.admission a JOIN app.program p USING (program_id)
                ORDER BY p.program_id
                """
            )
        )
    ).all()
    base_method = (
        await db.execute(
            text(
                "SELECT admission_method_id, method_code FROM app.admission_method ORDER BY 1 LIMIT 1"
            )
        )
    ).one()
    method_id = (
        await db.execute(
            text(
                """
                INSERT INTO app.admission_method (method_code, method_name, max_score, description, is_active)
                VALUES (:code, :name, :max, 'Dữ liệu mẫu', true)
                ON CONFLICT DO NOTHING RETURNING admission_method_id
                """
            ),
            {"code": SEED_METHOD[0], "name": SEED_METHOD[1], "max": SEED_METHOD[2]},
        )
    ).scalar_one_or_none() or (
        await db.execute(
            text("SELECT admission_method_id FROM app.admission_method WHERE method_code = :c"),
            {"c": SEED_METHOD[0]},
        )
    ).scalar_one()
    await identity(
        db,
        namespace,
        job_id,
        "admission_method",
        json.dumps({"natural": [SEED_METHOD[0]]}),
        {"admission_method_id": method_id},
    )
    methods = [(base_method[0], base_method[1]), (method_id, SEED_METHOD[0])]

    rng = random.Random(2025)
    for label, opened, days, count, accept_rate, confirm_rate, decided_rate, answered_rate in YEARS:
        start = date(opened.year, 1, 1)
        year_id = (
            await db.execute(
                text(
                    """
                    INSERT INTO app.admission_year (year_label, start_date, end_date, status)
                    VALUES (:label, :start, :end, 'CLOSED')
                    ON CONFLICT (year_label) DO UPDATE SET year_label = EXCLUDED.year_label
                    RETURNING admission_year_id
                    """
                ),
                {"label": label, "start": start, "end": date(opened.year, 12, 31)},
            )
        ).scalar_one()
        await identity(
            db,
            namespace,
            job_id,
            "admission_year",
            json.dumps({"natural": [f"SEED-{label}"]}),
            {"admission_year_id": year_id},
        )
        for index, applied in enumerate(application_dates(rng, opened, days, count), start=1):
            code = f"SEED-{opened.year}-{index:03d}"
            applicant_id = (
                await db.execute(
                    text(
                        """
                        INSERT INTO app.applicant
                            (full_name, date_of_birth, gender, email, province, created_at)
                        VALUES (:name, :dob, :gender, :email, :province, now())
                        RETURNING applicant_id
                        """
                    ),
                    {
                        "name": f"Thí sinh mẫu {opened.year}-{index:03d}",
                        "dob": date(opened.year - 18, rng.randint(1, 12), rng.randint(1, 28)),
                        "gender": rng.choice(["Male", "Female"]),
                        "email": f"seed-{opened.year}-{index:03d}@example.test",
                        "province": rng.choices(
                            [p for p, _ in PROVINCES], weights=[w for _, w in PROVINCES]
                        )[0],
                    },
                )
            ).scalar_one()
            program_id, program_code = rng.choice(programs)
            method_id_, method_code = methods[0] if rng.random() < 0.7 else methods[1]
            decided = index <= round(count * decided_rate)
            accepted = decided and rng.random() < accept_rate
            answered = accepted and rng.random() < answered_rate
            confirmed = answered and rng.random() < confirm_rate
            if not decided:
                status, enrollment = "APPLIED", None
            elif not accepted:
                status, enrollment = "REJECTED", None
            elif not answered:
                status, enrollment = "ACCEPTED", "PENDING"
            else:
                status, enrollment = "ACCEPTED", "CONFIRMED" if confirmed else "DECLINED"
            admission_id = (
                await db.execute(
                    text(
                        """
                        INSERT INTO app.admission
                            (applicant_id, program_id, preference_rank, admission_method_id,
                             admission_year_id, application_date, admission_score, admission_status,
                             enrollment_status, enrollment_date, created_at, revision)
                        VALUES (:applicant, :program, :rank, :method, :year, :applied, :score,
                                :status,
                                :enrollment, :enrolled, now(), 1)
                        RETURNING admission_id
                        """
                    ),
                    {
                        "applicant": applicant_id,
                        "program": program_id,
                        "rank": rng.choices([1, 2, 3], weights=[6, 3, 1])[0],
                        "method": method_id_,
                        "year": year_id,
                        "applied": applied,
                        "score": round(
                            rng.uniform(18, 28)
                            if accepted
                            else rng.uniform(12, 21)
                            if decided
                            else rng.uniform(14, 27),
                            2,
                        ),
                        "status": status,
                        "enrollment": enrollment,
                        "enrolled": date(opened.year, 8, rng.randint(5, 25)) if confirmed else None,
                    },
                )
            ).scalar_one()
            await identity(
                db,
                namespace,
                job_id,
                "applicant",
                json.dumps([code]),
                {"applicant_id": applicant_id},
            )
            await identity(
                db,
                namespace,
                job_id,
                "admission",
                json.dumps({"registration": [code, program_code, label, method_code]}),
                {"admission_id": admission_id},
            )


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--remove", action="store_true", help="Gỡ toàn bộ dữ liệu mẫu")
    args = parser.parse_args()
    async with async_session_factory() as db, db.begin():
        await remove(db)
        if not args.remove:
            await seed(db)
    print(
        "Đã gỡ dữ liệu mẫu."
        if args.remove
        else f"Đã seed dữ liệu tuyển sinh mẫu {', '.join(y[0] for y in YEARS)}."
    )


if __name__ == "__main__":
    asyncio.run(main())
