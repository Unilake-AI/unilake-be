-- Dấu vết Gold được kiểm tra bằng truy vấn con tương quan:
--   target_key ->> '<khóa chính>' = CAST(<bảng>.<khóa chính> AS varchar)
-- (staff_business_repo.attributed / last_sync). Không có index cho biểu thức này thì mỗi dòng
-- nghiệp vụ quét toàn bộ dấu vết cùng entity: O(n^2), dashboard Đào tạo treo vài phút khi
-- có vài trăm nghìn lượt đăng ký học phần. Index một phần theo từng khóa (chỉ các dòng có khóa đó).
BEGIN;
CREATE INDEX IF NOT EXISTS ix_gri_target_student_id ON app.gold_record_identity (entity, (target_key ->> 'student_id')) WHERE (target_key ->> 'student_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_enrollment_id ON app.gold_record_identity (entity, (target_key ->> 'enrollment_id')) WHERE (target_key ->> 'enrollment_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_enrollment_grade_id ON app.gold_record_identity (entity, (target_key ->> 'enrollment_grade_id')) WHERE (target_key ->> 'enrollment_grade_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_class_id ON app.gold_record_identity (entity, (target_key ->> 'class_id')) WHERE (target_key ->> 'class_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_class_lecturer_id ON app.gold_record_identity (entity, (target_key ->> 'class_lecturer_id')) WHERE (target_key ->> 'class_lecturer_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_course_id ON app.gold_record_identity (entity, (target_key ->> 'course_id')) WHERE (target_key ->> 'course_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_semester_id ON app.gold_record_identity (entity, (target_key ->> 'semester_id')) WHERE (target_key ->> 'semester_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_curriculum_id ON app.gold_record_identity (entity, (target_key ->> 'curriculum_id')) WHERE (target_key ->> 'curriculum_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_curriculum_course_id ON app.gold_record_identity (entity, (target_key ->> 'curriculum_course_id')) WHERE (target_key ->> 'curriculum_course_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_cohort_class_id ON app.gold_record_identity (entity, (target_key ->> 'cohort_class_id')) WHERE (target_key ->> 'cohort_class_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_program_id ON app.gold_record_identity (entity, (target_key ->> 'program_id')) WHERE (target_key ->> 'program_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_major_id ON app.gold_record_identity (entity, (target_key ->> 'major_id')) WHERE (target_key ->> 'major_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_faculty_id ON app.gold_record_identity (entity, (target_key ->> 'faculty_id')) WHERE (target_key ->> 'faculty_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_admission_id ON app.gold_record_identity (entity, (target_key ->> 'admission_id')) WHERE (target_key ->> 'admission_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_applicant_id ON app.gold_record_identity (entity, (target_key ->> 'applicant_id')) WHERE (target_key ->> 'applicant_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_admission_year_id ON app.gold_record_identity (entity, (target_key ->> 'admission_year_id')) WHERE (target_key ->> 'admission_year_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_admission_method_id ON app.gold_record_identity (entity, (target_key ->> 'admission_method_id')) WHERE (target_key ->> 'admission_method_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_employee_id ON app.gold_record_identity (entity, (target_key ->> 'employee_id')) WHERE (target_key ->> 'employee_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_assignment_id ON app.gold_record_identity (entity, (target_key ->> 'assignment_id')) WHERE (target_key ->> 'assignment_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_position_id ON app.gold_record_identity (entity, (target_key ->> 'position_id')) WHERE (target_key ->> 'position_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_qualification_id ON app.gold_record_identity (entity, (target_key ->> 'qualification_id')) WHERE (target_key ->> 'qualification_id') IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_gri_target_department_id ON app.gold_record_identity (entity, (target_key ->> 'department_id')) WHERE (target_key ->> 'department_id') IS NOT NULL;
-- Khóa ngoại lớn chưa có index, dùng trong join đăng ký/điểm/phân công giảng dạy.
CREATE INDEX IF NOT EXISTS ix_enrollment_class_id ON app.enrollment (class_id);
CREATE INDEX IF NOT EXISTS ix_class_semester_id ON app.class (semester_id);
CREATE INDEX IF NOT EXISTS ix_class_course_id ON app.class (course_id);
CREATE INDEX IF NOT EXISTS ix_class_lecturer_lecturer_id ON app.class_lecturer (lecturer_id);
CREATE INDEX IF NOT EXISTS ix_student_program_id ON app.student (program_id);
CREATE INDEX IF NOT EXISTS ix_admission_applicant ON app.admission (admission_year_id, applicant_id);
CREATE INDEX IF NOT EXISTS ix_curriculum_course_course_id ON app.curriculum_course (course_id);
COMMIT;
ANALYZE app.gold_record_identity;
