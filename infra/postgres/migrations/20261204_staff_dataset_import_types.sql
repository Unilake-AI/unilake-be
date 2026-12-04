BEGIN;

UPDATE app.dataset AS dataset
SET upload_import_types = policy.workflows::jsonb
FROM (VALUES
    ('hr', 'HR_DEPARTMENT', '[]'),
    ('hr', 'HR_EMPLOYEE', '["hr_employee"]'),
    ('hr', 'HR_LECTURER', '["hr_employee"]'),
    ('hr', 'HR_POSITION', '["hr_position_catalog"]'),
    ('hr', 'HR_QUALIFICATION', '["hr_qualification_catalog"]'),
    ('hr', 'HR_EMPLOYEE_QUALIFICATION', '["hr_qualification"]'),
    ('hr', 'HR_ASSIGNMENT', '["hr_assignment"]'),
    ('admissions', 'PTS_DANG_KY_XET_TUYEN', '["admissions_registration","admissions_results","admissions_enrollment","admissions_year_catalog","admissions_method_catalog"]')
) AS policy(domain, code, workflows)
WHERE dataset.domain = policy.domain
  AND dataset.dataset_code = policy.code
  AND dataset.upload_import_types IS NULL;

COMMIT;
