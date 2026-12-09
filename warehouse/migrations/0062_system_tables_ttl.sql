-- Protect small VPS disks from unbounded growth of operational system tables.
ALTER TABLE sys_task_runs MODIFY TTL started_at + INTERVAL 90 DAY;
ALTER TABLE sys_audit_log MODIFY TTL event_ts + INTERVAL 365 DAY;
