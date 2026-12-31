CREATE TABLE IF NOT EXISTS payroll_requests (
 employee_id BIGINT PRIMARY KEY, digest VARCHAR(64) UNIQUE NOT NULL,
 recipient VARCHAR(64) NOT NULL, requested_by BIGINT NOT NULL,
 issued BIGINT NOT NULL, expires BIGINT NOT NULL, completed BIGINT);
