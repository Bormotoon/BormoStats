ALTER TABLE sys_user_session DROP COLUMN IF EXISTS credential_generation;
ALTER TABLE dim_user_credential DROP COLUMN IF EXISTS credential_generation;
