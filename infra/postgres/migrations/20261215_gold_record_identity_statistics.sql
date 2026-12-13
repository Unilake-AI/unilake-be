-- Thống kê kết hợp cho (namespace, entity) của dấu vết Gold.
-- Hai cột tương quan (mỗi namespace gần như chỉ có vài entity) nhưng PostgreSQL mặc định coi
-- là độc lập, nên ước lượng số dấu vết khớp thấp hơn thực tế khoảng 14 lần (2.152 so với
-- 29.961). Khi đó kiểm tra "bản ghi đã qua Gold" của dashboard Tuyển sinh phía nhân viên
-- chọn Nested Loop Semi Join và so sánh ~449 triệu cặp (~48 s); có thống kê này thì chọn
-- Hash Join (~0,5 s).
BEGIN;
CREATE STATISTICS IF NOT EXISTS app.st_gold_record_identity_namespace_entity (ndistinct, dependencies, mcv)
    ON namespace, entity FROM app.gold_record_identity;
ANALYZE app.gold_record_identity;
COMMIT;
