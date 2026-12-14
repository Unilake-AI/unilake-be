BEGIN;

-- Preserve the source namespace shared by registration, results and enrollment.
WITH policies(code, name, workflow, description) AS (
    VALUES
      ('PTS_NAM_TUYEN_SINH', 'Danh mục năm tuyển sinh', 'admissions_year_catalog', 'Các kỳ tuyển sinh và thời gian áp dụng.'),
      ('PTS_PHUONG_THUC_XET_TUYEN', 'Danh mục phương thức xét tuyển', 'admissions_method_catalog', 'Mã phương thức, thang điểm và trạng thái áp dụng.'),
      ('PTS_KET_QUA_XET_TUYEN', 'Kết quả xét tuyển', 'admissions_results', 'Điểm và kết quả của hồ sơ xét tuyển đã có.'),
      ('PTS_KET_QUA_NHAP_HOC', 'Kết quả nhập học', 'admissions_enrollment', 'Trạng thái và ngày xác nhận nhập học của hồ sơ đã có.')
)
INSERT INTO app.dataset (dataset_code, dataset_name, domain, source_system_id, data_layer_id,
                         owner_department_id, status, description, upload_import_types)
SELECT p.code, p.name, d.domain, d.source_system_id, d.data_layer_id,
       d.owner_department_id, 'ACTIVE', p.description, jsonb_build_array(p.workflow)
FROM policies p
JOIN app.dataset d ON d.dataset_code = 'PTS_DANG_KY_XET_TUYEN' AND d.domain = 'admissions'
JOIN app.data_layer l ON l.data_layer_id = d.data_layer_id AND l.layer_code = 'BRONZE'
JOIN app.source_system s ON s.source_system_id = d.source_system_id AND s.is_active
JOIN app.department dep ON dep.department_id = d.owner_department_id AND dep.department_code = 'PTS' AND dep.status = 'ACTIVE'
WHERE d.status = 'ACTIVE' AND NOT EXISTS (
    SELECT 1 FROM app.dataset existing
    WHERE existing.domain = d.domain AND existing.source_system_id = d.source_system_id
      AND existing.data_layer_id = d.data_layer_id AND existing.owner_department_id = d.owner_department_id
      AND existing.status = 'ACTIVE' AND existing.upload_import_types = jsonb_build_array(p.workflow)
)
ON CONFLICT (dataset_code) DO UPDATE SET upload_import_types = EXCLUDED.upload_import_types
WHERE app.dataset.domain = EXCLUDED.domain
  AND app.dataset.source_system_id = EXCLUDED.source_system_id
  AND app.dataset.data_layer_id = EXCLUDED.data_layer_id
  AND app.dataset.owner_department_id = EXCLUDED.owner_department_id
  AND app.dataset.status = 'ACTIVE' AND app.dataset.upload_import_types IS NULL;

-- Copy reviewed history into each new equivalent scope and keep the original scope intact.
INSERT INTO app.import_mapping_revision (
    dataset_id, department_id, domain, source_system_id, source_type, workflow,
    contract_fingerprint, revision, configuration, changed_by, change_reason, changed_at
)
SELECT target.dataset_id, r.department_id, r.domain, r.source_system_id, r.source_type, r.workflow,
       r.contract_fingerprint, r.revision, r.configuration, r.changed_by, r.change_reason, r.changed_at
FROM app.import_mapping_revision r
JOIN app.dataset original ON original.dataset_id = r.dataset_id AND original.dataset_code = 'PTS_DANG_KY_XET_TUYEN'
JOIN app.dataset target ON target.domain = r.domain AND target.source_system_id = r.source_system_id
    AND target.owner_department_id IS NOT DISTINCT FROM r.department_id
    AND target.data_layer_id = original.data_layer_id AND target.status = 'ACTIVE'
    AND target.upload_import_types = jsonb_build_array(r.workflow)
WHERE target.dataset_id <> original.dataset_id
  AND r.workflow IN ('admissions_year_catalog', 'admissions_method_catalog', 'admissions_results', 'admissions_enrollment')
  AND NOT EXISTS (SELECT 1 FROM app.import_mapping_revision previous
      WHERE previous.dataset_id=target.dataset_id AND previous.source_type=r.source_type
        AND previous.workflow=r.workflow AND previous.contract_fingerprint=r.contract_fingerprint)
ON CONFLICT DO NOTHING;

UPDATE app.dataset d
SET upload_import_types = COALESCE(d.upload_import_types, '["admissions_registration","admissions_results","admissions_enrollment","admissions_year_catalog","admissions_method_catalog"]'::jsonb) - ARRAY(
    SELECT workflow FROM unnest(ARRAY['admissions_results','admissions_enrollment','admissions_year_catalog','admissions_method_catalog']) AS workflow
    WHERE EXISTS (SELECT 1 FROM app.dataset dedicated
        WHERE dedicated.dataset_id <> d.dataset_id AND dedicated.domain = d.domain
          AND dedicated.source_system_id = d.source_system_id AND dedicated.status = 'ACTIVE'
          AND dedicated.data_layer_id = d.data_layer_id AND dedicated.owner_department_id = d.owner_department_id
          AND dedicated.upload_import_types = jsonb_build_array(workflow))
)
WHERE d.dataset_code = 'PTS_DANG_KY_XET_TUYEN' AND d.domain = 'admissions' AND d.status = 'ACTIVE';

COMMIT;
