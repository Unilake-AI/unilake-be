BEGIN;

CREATE OR REPLACE VIEW nlq_academic.course_grade_distribution WITH (security_barrier = true) AS
WITH grade_counts AS (
    SELECT semester_code, academic_year, course_code, course_name,
           NULLIF(UPPER(BTRIM(letter_grade)), '') AS grade, count(*) AS grade_count
    FROM nlq_academic.grades
    GROUP BY semester_code, academic_year, course_code, course_name,
             NULLIF(UPPER(BTRIM(letter_grade)), '')
)
SELECT semester_code, academic_year, course_code, course_name,
       COALESCE(sum(grade_count) FILTER (WHERE grade IS NOT NULL), 0)::bigint AS graded_count,
       COALESCE(jsonb_object_agg(grade, grade_count) FILTER (WHERE grade IS NOT NULL), '{}'::jsonb) AS grade_counts
FROM grade_counts
GROUP BY semester_code, academic_year, course_code, course_name;

GRANT SELECT ON nlq_academic.course_grade_distribution
TO unilake_nlq_1, unilake_nlq_3, unilake_nlq_5, unilake_nlq_7;

-- Keep the published F-specific interface for existing reports and SQL queries.
CREATE OR REPLACE VIEW nlq_academic.course_grade_statistics WITH (security_barrier = true) AS
SELECT semester_code, academic_year, course_code, course_name, graded_count, failed_count,
       100.0 * failed_count / NULLIF(graded_count, 0) AS fail_rate_percent
FROM (
    SELECT semester_code, academic_year, course_code, course_name, graded_count,
           COALESCE((grade_counts ->> 'F')::bigint, 0) AS failed_count
    FROM nlq_academic.course_grade_distribution
) counts;

COMMIT;
