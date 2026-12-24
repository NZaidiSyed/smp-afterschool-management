ALTER TABLE students ADD COLUMN pending_status text, ADD COLUMN pending_status_date text;
ALTER TABLE student_status_changes ADD COLUMN change_date text;
ALTER TABLE staff_schedules ADD UNIQUE(staff_id,week_start,weekday);
CREATE UNIQUE INDEX one_centre ON organizations ((true));
CREATE UNIQUE INDEX unique_account ON app_users(lower(email));
CREATE TABLE security_settings (
  singleton boolean PRIMARY KEY DEFAULT true CHECK(singleton),
  session_minutes integer NOT NULL DEFAULT 60 CHECK(session_minutes BETWEEN 5 AND 480),
  max_attempts integer NOT NULL DEFAULT 5 CHECK(max_attempts BETWEEN 2 AND 10)
);
INSERT INTO security_settings DEFAULT VALUES;
CREATE TABLE credentials (
  account uuid PRIMARY KEY REFERENCES app_users(id) ON DELETE CASCADE,
  password_hash text NOT NULL, factor bytea, last_step bigint
);
CREATE TABLE web_sessions (
  digest bytea PRIMARY KEY, account uuid NOT NULL REFERENCES credentials(account) ON DELETE CASCADE,
  centre uuid NOT NULL REFERENCES organizations(id), expires timestamptz NOT NULL
);
CREATE INDEX session_expiry ON web_sessions(expires);
CREATE TABLE login_limits (bucket bytea PRIMARY KEY, attempts integer NOT NULL, reset_at timestamptz NOT NULL);
CREATE TABLE security_events (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(), occurred timestamptz DEFAULT now(),
  actor uuid, event text NOT NULL, status integer NOT NULL
);
