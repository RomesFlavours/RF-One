CREATE TABLE IF NOT EXISTS payroll_view_grant (
 employee_id BIGINT NOT NULL, account_id BIGINT NOT NULL,
 granted_by BIGINT NOT NULL, granted_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
 PRIMARY KEY(employee_id,account_id));
