BEGIN;

ALTER TABLE app.dataset ADD COLUMN IF NOT EXISTS upload_import_types jsonb;

UPDATE app.dataset d
SET upload_import_types = policy.allowed
FROM (VALUES
    ('PDT_KHOA', '[]'::jsonb),
    ('PDT_NGANH_DAO_TAO', '[]'::jsonb),
    ('PDT_CHUONG_TRINH_DAO_TAO', '[]'::jsonb),
    ('PDT_KHUNG_CHUONG_TRINH', '["academic_curriculum"]'::jsonb),
    ('PDT_SINH_VIEN', '["academic_student"]'::jsonb),
    ('PDT_LOP_SINH_HOAT', '[]'::jsonb),
    ('PDT_HOC_PHAN', '[]'::jsonb),
    ('PDT_HOC_KY', '[]'::jsonb),
    ('PDT_LOP_HOC_PHAN', '["academic_class"]'::jsonb),
    ('PDT_PHAN_CONG_GIANG_DAY', '[]'::jsonb),
    ('PDT_DANG_KY_HOC_PHAN', '["academic_enrollment"]'::jsonb),
    ('PDT_KET_QUA_HOC_TAP', '["academic_enrollment_grade"]'::jsonb)
) AS policy(code, allowed)
WHERE d.domain = 'academic'
  AND d.dataset_code = policy.code
  AND d.upload_import_types IS NULL;

COMMIT;
