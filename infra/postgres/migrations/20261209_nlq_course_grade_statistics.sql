BEGIN;

CREATE OR REPLACE VIEW nlq_academic.course_grade_statistics WITH (security_barrier = true) AS
WITH totals AS (
    SELECT semester_code, academic_year, course_code, course_name,
           count(letter_grade) AS graded_count,
           count(*) FILTER (WHERE letter_grade = 'F') AS failed_count
    FROM nlq_academic.grades
    GROUP BY semester_code, academic_year, course_code, course_name
)
SELECT semester_code, academic_year, course_code, course_name, graded_count, failed_count,
       100.0 * failed_count / NULLIF(graded_count, 0) AS fail_rate_percent
FROM totals;

GRANT SELECT ON nlq_academic.course_grade_statistics
TO unilake_nlq_1, unilake_nlq_3, unilake_nlq_5, unilake_nlq_7;

COMMIT;
