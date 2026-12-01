-- Bind every newly opened session to the exact password generation verified by login.
-- Existing credentials and sessions use generation zero until the next password change.
ALTER TABLE dim_user_credential ADD COLUMN IF NOT EXISTS credential_generation UInt64 DEFAULT 0;
ALTER TABLE sys_user_session ADD COLUMN IF NOT EXISTS credential_generation UInt64 DEFAULT 0;
