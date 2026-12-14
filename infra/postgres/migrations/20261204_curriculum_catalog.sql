BEGIN;

UPDATE app.dataset AS dataset
SET status = 'ACTIVE',
    upload_import_types = COALESCE(dataset.upload_import_types, '[]'::jsonb)
        || '["academic_curriculum_catalog"]'::jsonb
WHERE dataset.dataset_code = 'PDT_KHUNG_CHUONG_TRINH'
  AND dataset.domain = 'academic'
  AND NOT COALESCE(jsonb_exists(dataset.upload_import_types, 'academic_curriculum_catalog'), false);

COMMIT;
