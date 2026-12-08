BEGIN;
SELECT pg_advisory_xact_lock(hashtextextended('unilake.nlq.business_views', 0));

CREATE SCHEMA IF NOT EXISTS nlq_internal;
CREATE SCHEMA IF NOT EXISTS nlq_academic;
CREATE SCHEMA IF NOT EXISTS nlq_admissions;
CREATE SCHEMA IF NOT EXISTS nlq_hr;
REVOKE ALL ON SCHEMA nlq_internal, nlq_academic, nlq_admissions, nlq_hr FROM PUBLIC;

-- Dataset IDs come from the API authorization check and expire with the query transaction.
CREATE OR REPLACE VIEW nlq_internal.records AS
SELECT d.domain, i.entity, i.target_key
FROM app.gold_record_identity i
JOIN app.gold_job j ON j.job_id = i.last_gold_job_id
JOIN app.dataset d ON d.dataset_id = j.dataset_id AND d.domain = j.domain
WHERE d.status = 'ACTIVE'
  AND d.dataset_id = ANY(COALESCE(NULLIF(current_setting('unilake.nlq_dataset_ids', true), ''), '{}')::bigint[]);

CREATE OR REPLACE VIEW nlq_academic.students WITH (security_barrier = true) AS
SELECT s.student_id, s.student_status, s.gender, y.year_label AS admission_year,
       p.program_code, p.program_name, m.major_code, m.major_name, f.faculty_name, cc.cohort_code
FROM app.student s
JOIN app.admission_year y USING (admission_year_id)
JOIN app.program p USING (program_id)
JOIN app.major m USING (major_id)
LEFT JOIN app.faculty f USING (faculty_id)
LEFT JOIN app.cohort_class cc USING (cohort_class_id)
WHERE s.student_id IN (SELECT (target_key->>'student_id')::bigint
                       FROM nlq_internal.records WHERE domain = 'academic' AND entity = 'student');

CREATE OR REPLACE VIEW nlq_academic.programs WITH (security_barrier = true) AS
SELECT p.program_code, p.program_name, p.degree_level, p.duration_years, p.status,
       m.major_code, m.major_name, f.faculty_name
FROM app.program p
JOIN app.major m USING (major_id)
LEFT JOIN app.faculty f USING (faculty_id)
WHERE p.program_id IN (SELECT (target_key->>'program_id')::bigint
                       FROM nlq_internal.records WHERE domain = 'academic' AND entity = 'program');

CREATE OR REPLACE VIEW nlq_academic.cohort_classes WITH (security_barrier = true) AS
SELECT cc.cohort_code, cc.cohort_name, cc.status, y.year_label AS admission_year,
       p.program_code, p.program_name, m.major_code, m.major_name
FROM app.cohort_class cc
JOIN app.admission_year y USING (admission_year_id)
JOIN app.program p USING (program_id)
JOIN app.major m USING (major_id)
WHERE cc.cohort_class_id IN (SELECT (target_key->>'cohort_class_id')::bigint
                            FROM nlq_internal.records WHERE domain = 'academic' AND entity = 'cohort_class');

CREATE OR REPLACE VIEW nlq_academic.courses WITH (security_barrier = true) AS
SELECT c.course_code, c.course_name, c.credit_hours, c.status
FROM app.course c
WHERE c.course_id IN (SELECT (target_key->>'course_id')::bigint
                      FROM nlq_internal.records WHERE domain = 'academic' AND entity = 'course');

CREATE OR REPLACE VIEW nlq_academic.course_sections WITH (security_barrier = true) AS
SELECT cl.class_code, cl.class_status, cl.max_capacity, cl.room, c.course_code, c.course_name,
       s.semester_code, s.academic_year, s.start_date AS semester_start, s.end_date AS semester_end
FROM app.class cl
JOIN app.course c USING (course_id)
JOIN app.semester s USING (semester_id)
WHERE cl.class_id IN (SELECT (target_key->>'class_id')::bigint
                      FROM nlq_internal.records WHERE domain = 'academic' AND entity = 'class');

CREATE OR REPLACE VIEW nlq_academic.enrollments WITH (security_barrier = true) AS
SELECT e.enrollment_id, e.student_id, e.enrollment_status, e.enrollment_date, cl.class_code,
       s.semester_code, s.academic_year, c.course_code, c.course_name
FROM app.enrollment e
JOIN app.class cl USING (class_id)
JOIN app.semester s USING (semester_id)
JOIN app.course c USING (course_id)
WHERE e.enrollment_id IN (SELECT (target_key->>'enrollment_id')::bigint
                           FROM nlq_internal.records WHERE domain = 'academic' AND entity = 'enrollment');

CREATE OR REPLACE VIEW nlq_academic.grades WITH (security_barrier = true) AS
SELECT g.enrollment_id, e.student_id, cl.class_code, s.semester_code, s.academic_year,
       c.course_code, c.course_name, g.midterm_score, g.final_score, g.total_score, g.letter_grade
FROM app.enrollment_grade g
JOIN app.enrollment e USING (enrollment_id)
JOIN app.class cl USING (class_id)
JOIN app.semester s USING (semester_id)
JOIN app.course c USING (course_id)
WHERE g.enrollment_grade_id IN (SELECT (target_key->>'enrollment_grade_id')::bigint
                                 FROM nlq_internal.records WHERE domain = 'academic' AND entity = 'enrollment_grade');

CREATE OR REPLACE VIEW nlq_admissions.applications WITH (security_barrier = true) AS
SELECT a.admission_id, a.applicant_id, a.preference_rank, a.application_date, a.admission_score,
       a.admission_status, a.enrollment_status, a.enrollment_date, y.year_label AS admission_year,
       am.method_code, am.method_name, p.program_code, p.program_name, m.major_code, m.major_name
FROM app.admission a
JOIN app.admission_year y USING (admission_year_id)
JOIN app.admission_method am USING (admission_method_id)
JOIN app.program p USING (program_id)
JOIN app.major m USING (major_id)
WHERE a.admission_id IN (SELECT (target_key->>'admission_id')::bigint
                          FROM nlq_internal.records WHERE domain = 'admissions' AND entity = 'admission');

CREATE OR REPLACE VIEW nlq_admissions.applicants WITH (security_barrier = true) AS
SELECT a.applicant_id, a.gender, a.province
FROM app.applicant a
WHERE a.applicant_id IN (SELECT (target_key->>'applicant_id')::bigint
                          FROM nlq_internal.records WHERE domain = 'admissions' AND entity = 'applicant');

CREATE OR REPLACE VIEW nlq_hr.employees WITH (security_barrier = true) AS
SELECT e.employee_id, e.employee_status, e.gender, e.hire_date
FROM app.employee e
WHERE e.employee_id IN (SELECT (target_key->>'employee_id')::bigint
                         FROM nlq_internal.records WHERE domain = 'hr' AND entity = 'employee');

CREATE OR REPLACE VIEW nlq_hr.assignments WITH (security_barrier = true) AS
SELECT a.assignment_id, a.employee_id, d.department_code, d.department_name, p.position_name,
       a.start_date, a.end_date, a.is_primary, a.assignment_status
FROM app.assignment a
JOIN app.department d USING (department_id)
JOIN app.position p USING (position_id)
WHERE a.assignment_id IN (SELECT (target_key->>'assignment_id')::bigint
                           FROM nlq_internal.records WHERE domain = 'hr' AND entity = 'assignment');

CREATE OR REPLACE VIEW nlq_hr.lecturers WITH (security_barrier = true) AS
SELECT l.employee_id, l.academic_degree, l.academic_title, l.research_field
FROM app.lecturer l
WHERE l.employee_id IN (SELECT (target_key->>'employee_id')::bigint
                        FROM nlq_internal.records WHERE domain = 'hr' AND entity = 'lecturer');

-- Masks: academic=1, admissions=2, hr=4. Each execution role sees only its schemas.
DO $$
DECLARE
    mask integer;
    i integer;
    schemas text[] := ARRAY['nlq_academic', 'nlq_admissions', 'nlq_hr'];
    execution_role text;
    reader_name text := COALESCE(NULLIF(current_setting('unilake.nlq_reader', true), ''), 'unilake_reader');
BEGIN
    FOR mask IN 1..7 LOOP
        execution_role := 'unilake_nlq_' || mask;
        IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = execution_role) THEN
            EXECUTE format('CREATE ROLE %I NOLOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOREPLICATION NOBYPASSRLS', execution_role);
        END IF;
        FOR i IN 1..3 LOOP
            IF (mask & (1 << (i - 1))) <> 0 THEN
                EXECUTE format('GRANT USAGE ON SCHEMA %I TO %I', schemas[i], execution_role);
                EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA %I TO %I', schemas[i], execution_role);
            END IF;
        END LOOP;
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = reader_name) THEN
            EXECUTE format('GRANT %I TO %I WITH INHERIT FALSE, SET TRUE', execution_role, reader_name);
        END IF;
    END LOOP;
END $$;
COMMIT;
