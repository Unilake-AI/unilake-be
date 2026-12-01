-- Danh mục chức vụ cơ bản để Admin có thể phân công ngay trên màn hình quản trị.
-- Dùng mã cố định để chạy lại không sinh chức vụ trùng; giữ nguyên chức vụ đã được sửa hoặc nạp từ HR.
INSERT INTO app.position (
    position_code, position_name, position_level
) VALUES
    ('TP', 'Trưởng phòng', 'Management'),
    ('NV', 'Nhân viên', 'Staff')
ON CONFLICT (position_code) DO NOTHING;
